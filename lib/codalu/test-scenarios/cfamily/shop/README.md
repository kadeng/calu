# C, C++ and CUDA in one project

`include/shop/store.h` and `src/store.cpp` have a class library, `c/` a C program and `gpu/` a CUDA kernel. Common names
such as `get` and `run` occur in all of them. `lib/codalu/tests/test_c_family.py` says which answer each use has to get,
with and without `clangd`. A use is named by the text in quotes on its line.

There is no `compile_commands.json`: `include` has to be found by the `#include` lines, and no CUDA SDK is needed.
