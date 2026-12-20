use core::ffi::CStr;
use core::mem;
use core::slice;

use pyo3::buffer::PyUntypedBuffer;
use pyo3::exceptions::{PyBufferError, PyValueError};
use pyo3::prelude::*;

use crate::scoring::taat::{F64Slice, Int32Slice};

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum Int32Kind {
    Signed,
    Unsigned,
}

fn parse_format_byte(format: &CStr) -> PyResult<u8> {
    let bytes = format.to_bytes();
    match bytes {
        [code] | [b'@', code] | [b'=', code] => Ok(*code),
        #[cfg(target_endian = "little")]
        [b'<', code] => Ok(*code),
        #[cfg(target_endian = "big")]
        [b'>', code] => Ok(*code),
        [prefix, _] if matches!(*prefix, b'<' | b'>' | b'!') => Err(PyBufferError::new_err(
            "buffer endianness does not match native byte order",
        )),
        _ => Err(PyValueError::new_err(format!(
            "unsupported buffer format: {:?}",
            format
        ))),
    }
}

fn validate_1d_contiguous(obj: &Bound<'_, PyAny>, label: &str) -> PyResult<PyUntypedBuffer> {
    let buf = PyUntypedBuffer::get(obj)?;
    if buf.dimensions() != 1 {
        return Err(PyValueError::new_err(format!(
            "{label} buffer must be 1-dimensional, got {} dimensions",
            buf.dimensions()
        )));
    }
    if !buf.is_c_contiguous() {
        return Err(PyBufferError::new_err(format!(
            "{label} buffer must be C-contiguous"
        )));
    }
    if buf.suboffsets().is_some() {
        return Err(PyBufferError::new_err(format!(
            "{label} buffer must not have suboffsets"
        )));
    }
    if buf.item_count() > 0 && buf.buf_ptr().is_null() {
        return Err(PyBufferError::new_err(format!(
            "{label} buffer pointer is null"
        )));
    }
    Ok(buf)
}

/// Zero-copy validated 1D C-contiguous 32-bit integer buffer (`"i"`/`"I"`).
///
/// Supports unaligned `.yny` mmap views by falling back to byte slices.
pub struct Int32Buffer {
    buf: PyUntypedBuffer,
    kind: Int32Kind,
    len: usize,
}

impl Int32Buffer {
    pub fn from_py(obj: &Bound<'_, PyAny>, label: &str) -> PyResult<Self> {
        let buf = validate_1d_contiguous(obj, label)?;
        if buf.item_size() != 4 {
            return Err(PyValueError::new_err(format!(
                "{label} buffer must have 4-byte elements, got {} bytes",
                buf.item_size()
            )));
        }
        let code = parse_format_byte(buf.format())?;
        let kind = match code {
            b'i' | b'l' => Int32Kind::Signed,
            b'I' | b'L' => Int32Kind::Unsigned,
            _ => {
                return Err(PyValueError::new_err(format!(
                    "{label} buffer must use format 'i' or 'I', got {:?}",
                    buf.format()
                )));
            }
        };
        let len = buf.item_count();
        Ok(Self { buf, kind, len })
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.len
    }

    #[inline]
    pub fn as_slice(&self) -> Int32Slice<'_> {
        if self.len == 0 {
            return match self.kind {
                Int32Kind::Signed => Int32Slice::I32(&[]),
                Int32Kind::Unsigned => Int32Slice::U32(&[]),
            };
        }
        let ptr = self.buf.buf_ptr();
        match self.kind {
            Int32Kind::Signed => {
                if ptr.align_offset(mem::align_of::<i32>()) == 0 {
                    // SAFETY: `buf` is kept alive for `&self`, validated 1D C-contiguous,
                    // 4-byte signed native-endian integers, non-null, and properly aligned.
                    let slice = unsafe { slice::from_raw_parts(ptr.cast::<i32>(), self.len) };
                    Int32Slice::I32(slice)
                } else {
                    // SAFETY: Same lifetime/validity guarantees; byte slices have alignment 1.
                    let bytes = unsafe {
                        slice::from_raw_parts(
                            ptr.cast::<u8>(),
                            self.len.checked_mul(4).expect("buffer byte length overflow"),
                        )
                    };
                    Int32Slice::UnalignedI32(bytes)
                }
            }
            Int32Kind::Unsigned => {
                if ptr.align_offset(mem::align_of::<u32>()) == 0 {
                    // SAFETY: `buf` is kept alive for `&self`, validated 1D C-contiguous,
                    // 4-byte unsigned native-endian integers, non-null, and properly aligned.
                    let slice = unsafe { slice::from_raw_parts(ptr.cast::<u32>(), self.len) };
                    Int32Slice::U32(slice)
                } else {
                    // SAFETY: Same lifetime/validity guarantees; byte slices have alignment 1.
                    let bytes = unsafe {
                        slice::from_raw_parts(
                            ptr.cast::<u8>(),
                            self.len.checked_mul(4).expect("buffer byte length overflow"),
                        )
                    };
                    Int32Slice::UnalignedU32(bytes)
                }
            }
        }
    }

    pub fn release(self, py: Python<'_>) {
        self.buf.release(py);
    }
}

/// Zero-copy validated 1D C-contiguous float64 buffer (`"d"`).
///
/// Supports unaligned `.yny` mmap views by falling back to byte slices.
pub struct F64Buffer {
    buf: PyUntypedBuffer,
    len: usize,
}

impl F64Buffer {
    pub fn from_py(obj: &Bound<'_, PyAny>, label: &str) -> PyResult<Self> {
        let buf = validate_1d_contiguous(obj, label)?;
        if buf.item_size() != 8 {
            return Err(PyValueError::new_err(format!(
                "{label} buffer must have 8-byte elements, got {} bytes",
                buf.item_size()
            )));
        }
        let code = parse_format_byte(buf.format())?;
        if code != b'd' {
            return Err(PyValueError::new_err(format!(
                "{label} buffer must use format 'd', got {:?}",
                buf.format()
            )));
        }
        let len = buf.item_count();
        Ok(Self { buf, len })
    }

    #[inline]
    pub fn as_slice(&self) -> F64Slice<'_> {
        if self.len == 0 {
            return F64Slice::Aligned(&[]);
        }
        let ptr = self.buf.buf_ptr();
        if ptr.align_offset(mem::align_of::<f64>()) == 0 {
            // SAFETY: `buf` is kept alive for `&self`, validated 1D C-contiguous,
            // 8-byte native-endian float64 values, non-null, and properly aligned.
            let slice = unsafe { slice::from_raw_parts(ptr.cast::<f64>(), self.len) };
            F64Slice::Aligned(slice)
        } else {
            // SAFETY: Same lifetime/validity guarantees; byte slices have alignment 1.
            let bytes = unsafe {
                slice::from_raw_parts(
                    ptr.cast::<u8>(),
                    self.len.checked_mul(8).expect("buffer byte length overflow"),
                )
            };
            F64Slice::Unaligned(bytes)
        }
    }

    pub fn release(self, py: Python<'_>) {
        self.buf.release(py);
    }
}
