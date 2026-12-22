# New members with common names

Two files differ between `before/` (the state Calu judged) and `after/` (the checkout now).
Each gets a member with a common name that did not exist before:

| File | What is new | What it does to other code |
|---|---|---|
| `web/entry.ts` | the interface `Place` with the field `path` | nothing: no code could use it before |
| `src/shapes/pages.py` | the class `Card` with the method `render`, and `Page` inherits from it, no longer from `Sheet` | `page.render()` ran `Sheet.render` before and runs `Card.render` now |

The other files are the same in both states. They hold code that uses the two names:

| Unit | What it uses | To judge again because a name changed its meaning |
|---|---|---|
| `src/shapes/use.py`: `shown` | `page.render()` on a `Page` | yes |
| `src/shapes/use.py`: `every` | `render()` on things of an unknown class | no |
| `web/listing.ts`: `joined`, `opened`, `longest` | `path` on objects of an unknown type | no |

codalu can't rule out that the units of the last two rows use the new members, so it answers
"unknown" there. In a real project a name such as `path` has hundreds of these places, and Calu
once sent all of them to review. They're still looked at: a new unit's users are looked up on
their own, and that lookup asks a model which undecided places matter.
