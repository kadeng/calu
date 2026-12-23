# A name of the standard library means a unit of the project afterwards

[`moved_functions`](../moved_functions/README.md) shows the rule: code keeps its verdict when a
function it calls only moves (requirement 126). Here nothing has moved. Only the two import
lines of `src/app/settings.py` differ:

| Name | `before/` | `after/` |
|---|---|---|
| `loads` | `json.loads` of the standard library | `compat.json.loads`, which parses nothing |
| `digits` | `string.digits` of the standard library | `compat.string.digits`, which has two digits only |

`src/compat/` is the same in both states. Each old id is the end of the new one, and Codalu
also takes the end of an id when it is asked for a unit. So `json.loads` in the state before
must not be taken for `compat.json.loads`, which would look like a move.

To judge again are `read`, which calls `loads`, and `is_number`, which reads `digits`. `idle`
uses neither, and `raw` in `src/app/raw.py` used `compat.json.loads` all along.
