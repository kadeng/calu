# Rust places only a type checker can decide

`shop/src/store.rs` has types, traits and functions with common names. `uses.rs` uses the same names on values Codalu
can't type itself, also inside macros. `lib/codalu/tests/test_rust_oracle.py` says which answer each use has to get,
with and without `rust-analyzer`. A use is named by the text in quotes on its line.

`parts` is another package of the project, and `remotelib` stands for a library: it is a package beside the project and not in the view.
