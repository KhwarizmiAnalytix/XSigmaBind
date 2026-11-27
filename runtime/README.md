# runtime/

Hand-written C++ shared by the C ABI, C#, Java and Excel backends (plan phases 6–10):
handle registry, cast table, forwarding-class support, function registry, plugin loader,
per-thread last error and XLOPER12 helpers.

Empty for now. The Python backend needs no runtime of its own: pybind11 supplies
holders, trampolines and exception translation.
