//! 为 Python 扩展配置平台所需的链接参数。

fn main() {
    pyo3_build_config::add_extension_module_link_args();
}
