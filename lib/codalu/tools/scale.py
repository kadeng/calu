"""Run the two-view benchmark on a generated Python checkout.

By default this writes 10,000 modules of 300 lines each under the system's
temporary directory. Each group of 20 modules shares a pricing rule. Every
module has a different implementation of the method read. These two lookups
exercise the difference between an uncommon name and a very common one.
The generator and worker never execute the generated code.
"""

import argparse
import json
import os
import tempfile
from pathlib import Path

from benchmark import HERE, benchmark


def module_source(index):
    """Make one independent file with a known caller and enough work to index.

    Args:
        index: Zero-based module number. Modules are generated in order.

    Returns:
        Python source with a typed receiver, a call to a local or imported
        group function, and fourteen calculations with distinct constants.
    """
    group = index - index % 20
    rate = f"rate_{group}"
    if index == group:
        rule = f'''def {rate}(amount: int) -> int:
    """Apply this group's rate to the amount in cents."""
    return amount * {90 + index % 11} // 100'''
    else:
        rule = f"from prices_{group} import {rate}\n\n"
    header = f'''"""Price list {index} in cents."""

{rule}


class Store:
    """Price list for this branch."""

    def read(self, code: int) -> int:
        """Look up the pre-tax price for a product code."""
        return code + {index}


def quote(store: Store, code: int) -> int:
    """Return the adjusted price of a single item."""
    return {rate}(store.read(code))


'''
    parts = [header]
    for band in range(14):
        parts.append(f'''def subtotal_{band}(items: list[int], discount: int) -> int:
    """Apply the discount to the items in price band {band}.

    Args:
        items: Original prices in cents.
        discount: Percentage reduction, between zero and one hundred.

    Returns:
        Sale total in cents including the minimum handling fee.
    """
    if not items:
        return 0
    total = 0
    for item in items:
        price = max(item, {index + band})
        total += price * (100 - discount) // 100
    fee = max(5, len(items) // 2)
    return total + fee


''')
    return "".join(parts)


def main():
    """Generate a synthetic multi-module checkout and run the two-view benchmark on it.

    Reads ``--files`` (default 10,000) and ``--binary`` (defaulting to ``CODALU``
    or ``target/release/codalu``), writes the generated modules into a temporary
    directory, runs ``benchmark.benchmark`` (cold, overlay, disk refresh, and
    restart checks), and prints JSON-lines measurements to stdout. Exits with an
    error on invalid options, I/O errors, or snapshot disagreement.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=10_000)
    parser.add_argument("--binary", default=os.getenv("CODALU", HERE / "target/release/codalu"))
    parser.set_defaults(
        target="prices_0.rate_0",
        caller="prices_1.quote",
        also=["prices_0.Store.read"],
        settings="{}",
        repeat=5,
    )
    args = parser.parse_args()
    if args.files < 2:
        parser.error("use at least two modules for the cross-file call")
    with tempfile.TemporaryDirectory(prefix="codalu-scale-") as tmp:
        root = Path(tmp)
        lines = 0
        for number in range(args.files):
            data = module_source(number).encode()
            (root / f"prices_{number}.py").write_bytes(data)
            lines += data.count(b"\n")
        print(json.dumps({"generated_lines": lines}), flush=True)
        benchmark(args, root)


if __name__ == "__main__":
    main()
