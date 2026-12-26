//! 可选加速后端只处理可证明等价的输入，其余输入交由调用方回退处理。

use pyo3::prelude::*;
use pyo3::types::{PyAny, PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

/// 仅将非空且元素均为精确 `int` 并可表示为 `i64` 的列表或元组转换为整数向量。
fn ints(data: &Bound<'_, PyAny>) -> Option<Vec<i64>> {
    // 逐项判型后再收集数值以避免复制不支持输入的引用。
    if let Ok(l) = data.cast::<PyList>() {
        let n = l.len();
        if n == 0 {
            return None; // 空序列由调用方回退处理。
        }
        let mut out = Vec::with_capacity(n);
        for it in l.iter() {
            if !it.is_exact_instance_of::<PyInt>() {
                return None;
            }
            out.push(it.extract::<i64>().ok()?);
        }
        return Some(out);
    }
    if let Ok(t) = data.cast::<PyTuple>() {
        let n = t.len();
        if n == 0 {
            return None;
        }
        let mut out = Vec::with_capacity(n);
        for it in t.iter() {
            if !it.is_exact_instance_of::<PyInt>() {
                return None;
            }
            out.push(it.extract::<i64>().ok()?);
        }
        return Some(out);
    }
    None
}

/// 仅将非空且元素均为精确 `float` 的列表或元组转换为浮点向量。
fn floats(data: &Bound<'_, PyAny>) -> Option<Vec<f64>> {
    fn take<'py, I>(items: I, cap: usize) -> Option<Vec<f64>>
    where
        I: Iterator<Item = Bound<'py, PyAny>>,
    {
        let mut out = Vec::with_capacity(cap);
        for it in items {
            if !it.is_exact_instance_of::<PyFloat>() {
                return None;
            }
            out.push(it.extract::<f64>().ok()?);
        }
        Some(out)
    }
    if let Ok(l) = data.cast::<PyList>() {
        let n = l.len();
        if n == 0 {
            return None;
        }
        return take(l.iter(), n);
    }
    if let Ok(t) = data.cast::<PyTuple>() {
        let n = t.len();
        if n == 0 {
            return None;
        }
        return take(t.iter(), n);
    }
    None
}

// 定义由调用方按输入条件启用的基础算子。

/// 对精确整数序列单遍扫描并返回最小值。
#[pyfunction]
fn mn(py: Python<'_>, data: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
    let Some(v) = ints(data) else {
        return Ok(py.None());
    };
    let mut best = v[0];
    for &x in &v[1..] {
        if x < best {
            best = x;
        }
    }
    Ok(PyInt::new(py, best).into_any().unbind())
}

/// 对精确整数序列单遍扫描并返回最大值。
#[pyfunction]
fn mx(py: Python<'_>, data: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
    let Some(v) = ints(data) else {
        return Ok(py.None());
    };
    let mut best = v[0];
    for &x in &v[1..] {
        if x > best {
            best = x;
        }
    }
    Ok(PyInt::new(py, best).into_any().unbind())
}

/// 按顺序计算浮点序列平均值，并仅在整数和可精确表示时处理整数序列。
#[pyfunction]
fn av(py: Python<'_>, data: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
    if let Some(v) = floats(data) {
        let mut total: f64 = 0.0;
        for &x in &v {
            total += x;
        }
        let avg = total / (v.len() as f64);
        return Ok(PyFloat::new(py, avg).into_any().unbind());
    }
    let Some(v) = ints(data) else {
        return Ok(py.None());
    };
    let mut total: i64 = 0;
    for &x in &v {
        match total.checked_add(x) {
            Some(t) => total = t,
            None => return Ok(py.None()),
        }
    }
    const LIMIT: i64 = 1i64 << 53;
    if total > LIMIT || total < -LIMIT {
        return Ok(py.None());
    }
    let avg = (total as f64) / (v.len() as f64);
    Ok(PyFloat::new(py, avg).into_any().unbind())
}

/// 对精确整数序列按首次出现顺序去重。
#[pyfunction]
fn ds(py: Python<'_>, data: &Bound<'_, PyAny>) -> PyResult<Py<PyAny>> {
    let Some(v) = ints(data) else {
        return Ok(py.None());
    };
    let mut seen = std::collections::HashSet::with_capacity(v.len());
    let out = PyList::empty(py);
    for x in v {
        if seen.insert(x) {
            out.append(PyInt::new(py, x))?;
        }
    }
    Ok(out.into_any().unbind())
}

// 定义新增算子复用的 Python 类型读取工具。

/// 返回运行时的 `UNDEF` 单例供不支持的输入结果使用。
static UNDEF: pyo3::sync::PyOnceLock<Py<PyAny>> = pyo3::sync::PyOnceLock::new();

fn undef<'py>(py: Python<'py>) -> PyResult<&'py Bound<'py, PyAny>> {
    let p = UNDEF.get_or_try_init(py, || -> PyResult<Py<PyAny>> {
        Ok(py.import("dcg.runtime")?.getattr("UNDEF")?.unbind())
    })?;
    Ok(p.bind(py))
}

fn as_str(v: &Bound<'_, PyAny>) -> Option<String> {
    if !v.is_exact_instance_of::<PyString>() {
        return None;
    }
    v.extract::<String>().ok()
}

fn is_seq(v: &Bound<'_, PyAny>) -> bool {
    v.is_exact_instance_of::<PyList>() || v.is_exact_instance_of::<PyTuple>()
}

fn seq_items<'py>(v: &Bound<'py, PyAny>) -> Option<Vec<Bound<'py, PyAny>>> {
    if !is_seq(v) {
        return None;
    }
    let mut out = Vec::new();
    for item in v.try_iter().ok()? {
        out.push(item.ok()?);
    }
    Some(out)
}

/// 表示可精确读取的整数或浮点数值。
#[allow(dead_code)]
enum Num {
    I(i128),
    F(f64),
}

#[allow(dead_code)]
fn as_num(v: &Bound<'_, PyAny>) -> Option<Num> {
    if v.is_exact_instance_of::<PyInt>() {
        return v.extract::<i128>().ok().map(Num::I);
    }
    if v.is_exact_instance_of::<PyFloat>() {
        return v.extract::<f64>().ok().map(Num::F);
    }
    None
}

fn str_py(py: Python<'_>, s: &str) -> Py<PyAny> {
    PyString::new(py, s).into_any().unbind()
}

mod newfn;

#[pymodule]
fn _accel(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(mn, m)?)?;
    m.add_function(wrap_pyfunction!(mx, m)?)?;
    m.add_function(wrap_pyfunction!(av, m)?)?;
    m.add_function(wrap_pyfunction!(ds, m)?)?;
    newfn::register(m)?;
    Ok(())
}
