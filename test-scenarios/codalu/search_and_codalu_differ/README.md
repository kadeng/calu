# Where the word search and Codalu give different users

`Store.save` in `src/app/store.py` is the changed unit. Calu's word search finds every
place that holds the word `save`. Codalu resolves each place. The tests of enforce mode
(`tests/unit/test_codalu_enforce.py`) and of the honesty graph
(`tests/unit/test_codalu_session.py`) use this project.

| Unit | Word search | Codalu | Why |
|---|---|---|---|
| `client.keep`, `keep_on_disk`, `keep_in_vault` | found | reaches | A `Store`, a subclass that inherits `save`, and `Store` under another name |
| `client.keep_somewhere` | found | covered | The parameter is a `Base`, and `Store.save` overrides `Base.save` |
| `client.loose` | found | unknown | The parameter has no type |
| `store.Store.size` (the setter) | found | reaches | Calls `self.save` |
| `aliases` (top level) | found | reaches | `persist = Store.save` |
| `far.through_an_alias` | not found | reaches | It calls `persist`, imported from `aliases`; the word `save` doesn't occur in the file |
| `client.warm` | found | ruled out | The parameter is a `Cache`, an unrelated class with its own `save` |
| `store.Base.save`, `store.Cache.save` | found | no site | The search hit their definition lines |
| `client.idle` | not found | no site | Doesn't use it |
