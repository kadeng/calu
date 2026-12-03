"""The settings the VSCode settings dialog names by hand exist in calu's configuration.

The dialog builds its full list from the rows the bridge returns, so a new setting shows up
there by itself. Its cards also name some settings in the extension's own source: the
Honesty card links to the keys of `HONESTY_LINKS`. The card shows a link only for a key the
bridge lists. So a setting that is renamed in `calu.config` would lose its link without any
error. This test reads the list from the TypeScript source and checks each key against the
configuration. It reads one source file of the repository and runs no program.
"""

import re
from pathlib import Path

from calu.configdoc import setting_rows

SHARED = Path(__file__).resolve().parents[2] / "extensions/vscode/src/shared/settingsView.ts"
"""The module of the extension that holds `HONESTY_LINKS`."""


def honesty_links() -> list[str]:
    """Read the keys of `HONESTY_LINKS` from the extension's source.

    Returns:
        The quoted strings between the brackets of `export const HONESTY_LINKS = [ ... ]`,
        in their order.
    """
    text = SHARED.read_text(encoding="utf-8")
    found = re.search(r"export const HONESTY_LINKS = \[(.*?)\] as const;", text, re.DOTALL)
    assert found is not None, "HONESTY_LINKS is not declared as the test expects"
    return re.findall(r"'([^']+)'", found[1])


def test_every_setting_the_honesty_card_links_to_exists() -> None:
    """Each key of `HONESTY_LINKS` is a setting of the configuration, and the two settings
    that leave files out of the honesty checks (requirement 103) are among them."""
    keys = {key for key, _type, _default, _description in setting_rows()}
    links = honesty_links()
    assert links, "the list is empty"
    assert [key for key in links if key not in keys] == []
    assert "honesty.excluded_extensions" in links and "honesty.excluded_paths" in links
