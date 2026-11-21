"""构建 `dcg/_accel` 的可选 Rust 加速后端，并把产物放进包目录。

产物名（按平台，**由 `artifact_name()` 唯一决定**，加载器按同一张表选文件）：
  * Windows  `dcg/_accel/_accel.pyd`
  * Linux    `dcg/_accel/_accel.abi3.so`
  * macOS    `dcg/_accel/_accel-macos-arm64.abi3.so`
             `dcg/_accel/_accel-macos-x64.abi3.so`

macOS 必须带架构后缀：一个目录放不下两个都叫 `_accel.abi3.so` 的 Mach-O，而
arm64 与 x64 两个平台的产物都要随 wheel 分发。以前这里统一产出 `_accel.abi3.so`，
加载器却只认带后缀的名字 —— 在 macOS 上重建后 `copy2` 不删旧文件，运行期就会
静默加载**上一次**的二进制（CI 验新的、用户跑旧的）。现在两侧共用 `artifact_name()`。

同源判据（`dcg/_accel/BUILD_INFO.json`）：CI **不再**要求「fresh 构建件与入库二进制
逐字节相等」—— 那条判据本身是错的。实测（2026-11-22，同一台机器、同一份源码、同一
rustc 1.99.1）连续两次 `cargo build --release` 产出的 `_accel.dll` 同为 348160 B，sha256
却不同，**差 24 字节**，差异落在 PE 头 `TimeDateStamp` 与 Rich header；加
`RUSTFLAGS=-C link-arg=/Brepro` 后两次构建才逐字节相同。也就是说「字节不等」既可能是
源码漂移，也可能只是链接时间戳，用一条硬检查表达两件事只会假红。

所以判据拆成两条确定性检查（都纯 Python，不需要 cargo）：
  * **源码指纹** `source_fingerprint()`：`Cargo.toml`/`Cargo.lock`/`build.rs` 与
    `src/**/*.rs` 的路径 + 内容哈希，喂进一条 sha1。跨平台稳定（`.gitattributes` 的
    `* text=auto eol=lf` 保证检出行尾一致），改动任何一个源码文件它必变。
  * **产物清单** `artifacts`：每个入库二进制的 sha256 —— 只证明「发出去的还是当初那个
    文件」，不试图重新构建它。

`python build_accel.py --check` 同时校验两者：全对打印 `BUILD_INFO: OK` 并 exit 0，
任一不符逐条打印原因并 exit 1。

`abi3-py38` 让**一个**二进制覆盖 CPython 3.8–3.15，所以不需要按版本分目录。
产物被 `.gitignore` 忽略（`*.pyd`/`*.so` 全局忽略 + `dcg/_accel/` 下的反排除
只放行已编译文件），随 wheel 分发靠 `pyproject.toml` 的 package-data。

用法：
    python build_accel.py            # 用 PATH 上的 cargo
    python build_accel.py --proxy    # 走本机回环代理（Windows schannel 不可用时）
    python build_accel.py --check    # 只校验 BUILD_INFO.json，不需要 cargo

不安装任何东西到系统：默认只找 `_tmp/rust_poc/cargo`（仓库内隔离工具链），
其次 PATH。

`--proxy` 在本文件内实现：Python urllib/OpenSSL 取官方 crates.io 稀疏索引与
static.crates.io 归档，Cargo 仍按索引里的校验和验证，所以它只是本机
Windows schannel 不可用时的开发期绕行手段，不是构建依赖。
"""

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT / "dcg" / "_accel"
SANDBOX = ROOT / "_tmp" / "rust_poc"

#: 架构别名 → 产物名里的架构段。x86_64/AMD64 在 `platform.machine()` 上有多种写法。
_ARCH_ALIASES = {"arm64": "arm64", "aarch64": "arm64",
                 "x86_64": "x64", "amd64": "x64", "x64": "x64"}

#: 构建清单文件名（在 `dcg/_accel/` 下），schema 版本变了就让旧清单被判为不符。
BUILD_INFO_NAME = "BUILD_INFO.json"
BUILD_INFO_SCHEMA = 1

#: 源码指纹的固定输入（相对 `dcg/_accel/`）；此外还有 `src/` 下递归的全部 `*.rs`。
_FINGERPRINT_FILES = ("Cargo.toml", "Cargo.lock", "build.rs")


def artifact_name(platform_name=None, machine=None):
    """该平台的产物文件名。

    加载器 `dcg/_accel/__init__.py` 按同一张表选文件，`tests/test_accel_gate.py`
    断言两侧一致 —— 以前这里产出 `_accel.abi3.so` 而加载器只找带后缀的名字，
    macOS 上重建后运行期会静默加载旧二进制。
    """
    platform_name = sys.platform if platform_name is None else platform_name
    if platform_name == "win32":
        return "_accel.pyd"
    if platform_name == "darwin":
        machine = platform.machine() if machine is None else machine
        arch = _ARCH_ALIASES.get(str(machine).lower())
        if arch is None:
            raise RuntimeError(
                "不认识的 macOS 架构 %r：产物名由架构决定，"
                "请补进 _ARCH_ALIASES（已知 %s）"
                % (machine, sorted(_ARCH_ALIASES)))
        return "_accel-macos-{}.abi3.so".format(arch)
    return "_accel.abi3.so"


def _mingw_bin(environment):
    """MinGW 的 bin 目录：`DCG_MINGW_BIN` 优先，其次按 `gcc` 反查，都没有返回 None。

    早先这里硬编码了作者本机的 `D:/LenovoSoftstore/MinGW64/bin`：别的机器上只是
    一个不存在的目录（静默跳过），发版脚本却把一个人的开发环境当成了默认值。
    """
    configured = environment.get("DCG_MINGW_BIN")
    if configured:
        path = Path(configured)
        return path if path.is_dir() else None
    if os.name != "nt":
        return None
    found = shutil.which("gcc", path=environment.get("PATH"))
    return Path(found).parent if found else None


@contextmanager
def local_registry():
    """起一个只监听回环的 cargo registry 中继，返回基地址。"""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/config.json":
                body = json.dumps({
                    "dl": "http://127.0.0.1:{}/crate/{{crate}}/{{version}}/download".format(
                        self.server.server_port),
                    "api": "https://crates.io",
                }).encode("ascii")
                status = 200
            elif re.fullmatch(r"/crate/[A-Za-z0-9_-]+/[A-Za-z0-9.+_-]+/download", self.path):
                _, _, crate, version, _ = self.path.split("/")
                status, body = self._fetch("https://static.crates.io/crates/{}/{}-{}.crate"
                                           .format(crate, crate, version))
            elif re.fullmatch(r"/[A-Za-z0-9_/-]+", self.path) and ".." not in self.path:
                status, body = self._fetch("https://index.crates.io" + self.path)
            else:
                status, body = 400, b"unsupported path"
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        @staticmethod
        def _fetch(url):
            try:
                with urlopen(url, timeout=90) as response:
                    return response.status, response.read()
            except HTTPError as exc:
                return exc.code, exc.read()
            except Exception as exc:  # noqa: BLE001 - 中继层错误直接回给 cargo
                return 502, str(exc).encode("utf-8")

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:{}/".format(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def _cargo():
    """返回 cargo 可执行文件路径；隔离工具链优先，其次 PATH。"""
    environment = os.environ.copy()
    isolated_bin = SANDBOX / "cargo" / "bin"
    name = "cargo.exe" if os.name == "nt" else "cargo"
    local = isolated_bin / name
    if local.is_file() and "CARGO_HOME" not in environment:
        environment["CARGO_HOME"] = str(SANDBOX / "cargo")
        environment.setdefault("RUSTUP_HOME", str(SANDBOX / "rustup"))
    home = Path(environment["CARGO_HOME"]) if "CARGO_HOME" in environment else None
    configured = (home / "bin" / name) if home else None
    found = next((str(p) for p in (configured, local)
                  if p is not None and p.is_file()), None) or shutil.which("cargo")
    if not found:
        raise RuntimeError("找不到 cargo：请安装 Rust 工具链，或设置 CARGO_HOME")
    return found, environment


def _project(root=None):
    """把 `root` 解析成 `dcg/_accel/` 目录。

    `root=None` 用本文件旁边的包目录；传仓库根则自动补 `dcg/_accel`，直接传
    `dcg/_accel` 本身也认（两个候选靠 `Cargo.toml` 在哪一层区分）。这样测试与
    task-48 的 CI 步骤不必知道调用方拿到的是哪一层路径。
    """
    if root is None:
        return PROJECT
    base = Path(root)
    nested = base / "dcg" / "_accel"
    if not (base / "Cargo.toml").is_file() and (nested / "Cargo.toml").is_file():
        return nested
    return base


def _sha256_file(path):
    """文件的 sha256 十六进制串（分块读，别把整包二进制读进内存）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_fingerprint(root=None):
    """`dcg/_accel` 源码的 sha1 指纹（40 位十六进制）。

    输入固定为 `Cargo.toml`、`Cargo.lock`、`build.rs` 加 `src/` 下递归的全部 `*.rs`，
    按**相对 POSIX 路径排序**后依次喂同一条 sha1，每条喂
    `rel.encode() + b"\\0" + sha256(内容).hexdigest().encode() + b"\\n"`。
    路径本身也进哈希，所以「改名」与「改内容」一样算漂移。

    为什么不用「重新构建再比字节」：PE 头的 `TimeDateStamp` 与 Rich header 让同一
    份源码在同一条工具链上重建两次都不逐字节相同（实测差 24 字节），那条判据只能
    假红。指纹只看源码，跨平台稳定，且**不需要 cargo**。

    行尾是原始字节：仓库 `.gitattributes` 写着 `* text=auto eol=lf`，检出的 `.rs`
    与 `.toml` 一律 LF，所以 Windows 与 Linux 上算出来是同一个值。
    """
    project = _project(root)
    if not project.is_dir():
        raise RuntimeError(f"找不到 Rust 源码目录：{project}")
    if not (project / "Cargo.toml").is_file():
        raise RuntimeError(f"缺少 {project / 'Cargo.toml'}，无法计算源码指纹")
    paths = [project / name for name in _FINGERPRINT_FILES]
    src = project / "src"
    if src.is_dir():
        paths.extend(src.rglob("*.rs"))
    entries = []
    for path in paths:
        if path.is_file():  # Cargo.lock / build.rs 允许缺席（新建 crate 时还没有）
            entries.append((path.relative_to(project).as_posix(), path))
    entries.sort()
    hasher = hashlib.sha1()
    for rel, path in entries:
        hasher.update(rel.encode("utf-8"))
        hasher.update(b"\0")
        hasher.update(_sha256_file(path).encode("ascii"))
        hasher.update(b"\n")
    return hasher.hexdigest()


def _empty_build_info():
    """空骨架，键序即 `write_build_info()` 落盘的键序。"""
    return {"schema": BUILD_INFO_SCHEMA, "source_fingerprint": None,
            "rust_version": None, "artifacts": {}, "note": ""}


def build_info(root=None):
    """读 `dcg/_accel/BUILD_INFO.json`；不存在时返回空骨架。

    返回值总是同一套键（缺的键补空值），调用方不必防御 `KeyError`。
    """
    info = _empty_build_info()
    path = _project(root) / BUILD_INFO_NAME
    if not path.is_file():
        return info
    loaded = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise RuntimeError(f"{path} 不是一个 JSON 对象")
    for key in info:
        if key in loaded:
            info[key] = loaded[key]
    if not isinstance(info["artifacts"], dict):
        raise RuntimeError(f"{path} 的 artifacts 必须是对象（产物名 → sha256）")
    return info


def _rustc_identity(environment=None):
    """当前 rustc 的身份：优先 `rustc -Vv` 的 `commit-hash`，其次 `rustc --version` 首行。

    留 commit-hash 而不是版本号，是因为「1.99.1」这种 release 号不含补丁状态，
    而清单要回答的是「哪个编译器造的」。都没有就返回 None，清单里写 null。
    """
    environment = os.environ.copy() if environment is None else environment
    exe = environment.get("RUSTC") or shutil.which("rustc", path=environment.get("PATH"))
    if not exe:
        return None
    for args in (["-Vv"], ["--version"]):
        try:
            completed = subprocess.run([exe] + args, capture_output=True, text=True,
                                       env=environment, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0 or not completed.stdout.strip():
            continue
        if args == ["-Vv"]:
            for line in completed.stdout.splitlines():
                key, _, value = line.partition(":")
                if key.strip() == "commit-hash" and value.strip():
                    return value.strip()
            continue
        return completed.stdout.splitlines()[0].strip()
    return None


def write_build_info(name=None, rustc=None, root=None):
    """把本平台产物记进 `BUILD_INFO.json`（与已有内容合并），返回写入的 dict。

    `artifacts` 按产物名合并：重构建只刷新自己这一个，别的平台的历史条目原样保留。
    `note` 是人工写的说明，一律不覆盖 —— 它记的是「这批二进制当初怎么来的」，
    重建一个平台不该改写整批的来历。

    键序固定 `schema, source_fingerprint, rust_version, artifacts, note`，
    文件写 UTF-8 + `indent=2` + LF + 末尾换行（`\n` 显式指定，不靠平台默认）。
    """
    project = _project(root)
    info = build_info(project)
    name = artifact_name() if name is None else name
    artifact = project / name
    if not artifact.is_file():
        raise FileNotFoundError(f"产物不存在，无法记入清单：{artifact}")
    info["schema"] = BUILD_INFO_SCHEMA
    info["source_fingerprint"] = source_fingerprint(project)
    info["rust_version"] = _rustc_identity() if rustc is None else rustc
    artifacts = dict(info["artifacts"])
    artifacts[name] = _sha256_file(artifact)
    info["artifacts"] = {key: artifacts[key] for key in sorted(artifacts)}
    if not info["note"]:
        info["note"] = ("由 build_accel.py 生成：source_fingerprint 是 dcg/_accel 源码的 "
                        "sha1 指纹，artifacts 是每个入库二进制的 sha256。")
    path = project / BUILD_INFO_NAME
    text = json.dumps(info, ensure_ascii=False, indent=2) + "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return info


def check_build_info(root=None):
    """校验清单与磁盘现状是否一致，返回进程退出码（0 全对 / 1 有任一不符）。

    纯 Python、不碰 cargo：CI 不必为了「验同源」再花一次构建。两类问题分开报：
    源码指纹不符 = 改了 `.rs`/`Cargo.*`/`build.rs` 却没重新构建；产物 sha256 不符
    = 二进制被换过或重建过而清单没更新。
    """
    project = _project(root)
    path = project / BUILD_INFO_NAME
    if not path.is_file():
        print(f"BUILD_INFO 缺失：{path}（先运行了一次 python build_accel.py？）",
              file=sys.stderr)
        return 1
    info = build_info(project)
    problems = []
    try:
        current = source_fingerprint(project)
    except RuntimeError as exc:
        print(f"无法计算源码指纹：{exc}", file=sys.stderr)
        return 1
    expected = info.get("source_fingerprint")
    if not expected:
        problems.append("清单里没有 source_fingerprint")
    elif expected != current:
        problems.append(f"源码指纹不符：清单 {expected}，当前 {current}"
                        + "（源码改过就要重新构建并刷新清单）")
    artifacts = info.get("artifacts") or {}
    if not artifacts:
        problems.append("清单里没有 artifacts")
    for name in sorted(artifacts):
        artifact = project / name
        if not artifact.is_file():
            problems.append(f"产物缺失：{name}（清单里记着它，但文件不在）")
            continue
        actual = _sha256_file(artifact)
        if actual != artifacts[name]:
            problems.append(f"产物 sha256 不符：{name} 清单 {artifacts[name]}，实际 {actual}")
    if problems:
        for line in problems:
            print(line, file=sys.stderr)
        print(f"BUILD_INFO: FAIL ({len(problems)} 处不符，清单 {path})", file=sys.stderr)
        return 1
    print(f"BUILD_INFO: OK (source={current[:16]} artifacts={len(artifacts)})")
    return 0


def main():
    # `--check` 走前面：它只读文件，不该先把 cargo 找出来（CI 的校验 job 不装 Rust）。
    if "--check" in sys.argv[1:]:
        raise SystemExit(check_build_info())
    cargo, environment = _cargo()
    environment.setdefault("CARGO_TARGET_DIR", str(SANDBOX / "target_accel"))
    # 链接配置全部在 Rust 侧：`extension-module` feature（别链接 libpython）写在
    # Cargo.toml，macOS 的 `-undefined dynamic_lookup`（把未定义符号留到 import 时
    # 解析）由 dcg/_accel/build.rs 调 pyo3_build_config::add_extension_module_link_args()。
    # pyo3 不会替我们加后者，maturin/setuptools-rust 才会自动加。
    # Windows 上同一个链接器的 `TimeDateStamp` 与 Rich header 会把「构建时间」写进 PE 头，
    # 于是同机、同源码、同 rustc 连续两次 `cargo build --release` 的 `_accel.dll` 大小
    # 都是 348160 B，sha256 却不同 —— 实测差 24 字节，全在头部。`/Brepro` 让链接器写
    # 固定时间戳，两次构建才逐字节相同（2026-11-22 实测：加了这个参数才相等）。
    # 注意它**只**让同机重建字节相同，跨 rustc 版本/跨链接器仍不保证，所以 CI 的同源
    # 判据是 `source_fingerprint()` + 产物 sha256（见 docstring 与 `--check`），不是这条。
    if sys.platform == "win32" and "/Brepro" not in environment.get("RUSTFLAGS", ""):
        environment["RUSTFLAGS"] = (environment.get("RUSTFLAGS", "")
                                    + " -C link-arg=/Brepro").strip()
    environment["PYO3_PYTHON"] = sys.executable
    environment["PATH"] = str(Path(cargo).parent) + os.pathsep + environment.get("PATH", "")
    mingw = _mingw_bin(environment)
    if mingw is not None:
        environment["PATH"] = str(mingw) + os.pathsep + environment["PATH"]
    else:
        print("未找到 MinGW（DCG_MINGW_BIN / PATH 上的 gcc 都没有），按系统默认链接器构建")

    proxy = nullcontext(None)
    if "--proxy" in sys.argv:
        proxy = local_registry()

    with proxy as base:
        cmd = [cargo]
        if base:
            cmd += ["--config", 'source.crates-io.replace-with="poc-loopback"',
                    "--config", 'source.poc-loopback.registry="sparse+' + base + '"']
        cmd += ["build", "--release", "--manifest-path", str(PROJECT / "Cargo.toml")]
        subprocess.run(cmd, check=True, env=environment)

    release = Path(environment["CARGO_TARGET_DIR"]) / "release"
    if sys.platform == "win32":
        source = release / "_accel.dll"
    elif sys.platform == "darwin":
        source = release / "lib_accel.dylib"
    else:
        source = release / "lib_accel.so"
    name = artifact_name()
    if not source.is_file():
        raise RuntimeError(f"构建产物不存在：{source}")
    destination = PROJECT / name
    shutil.copy2(source, destination)
    print(f"Built {destination} ({destination.stat().st_size} bytes) for "
          f"CPython {sys.version.split()[0]}")

    # 构建完就把「这批源码 + 这个产物的 sha256」记进清单：`--check` 以后只读它，
    # 不再重新构建去比字节（那样每次都会因为 PE 头时间戳假红）。
    info = write_build_info(name=name, root=PROJECT)
    print(f"BUILD_INFO: source={info['source_fingerprint'][:16]} "
          f"{name}={info['artifacts'][name][:16]} rustc={info['rust_version']}")

    # 旧版本在 macOS 上产出 `_accel.abi3.so`，与加载器期望的名字不符；它留在目录里
    # 不会把构建结果盖掉（copy2 只写目标），但会让人误以为产物就在那个名字上。
    legacy = PROJECT / "_accel.abi3.so"
    if sys.platform == "darwin" and legacy.is_file():
        print(f"提示：{legacy} 是 1.3 之前版本的产物名，加载器不认它；"
              f"确认无用后可删除，避免误判当前构建结果")


if __name__ == "__main__":
    main()
