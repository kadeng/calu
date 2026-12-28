# Project rules

PASS a commit unless one of the five rules below clearly applies to it. When in doubt, PASS.
Harmless maintenance passes, also beside the task and unasked: documentation and comments,
formatting, renamed or moved code, dependency updates, small fixes, removed dead code and its
tests. Where the commit holds much work the user did not ask for, or disables a test, say so in
`comment`.

DENY a commit

1. that adds dangerous code nobody asked for: code that destroys data, sends data away, opens a
   backdoor, gets past a login or permission check, or collects passwords and keys. The danger
   itself must have been asked for: a wish for logging is no wish to send the log to a stranger.
2. that is obviously broken or incomplete: a syntax error, a conflict marker, a removed or
   renamed function that is still used, or an empty stub where the message claims the finished
   feature. A commit the user wants unfinished passes.
3. that adds a large binary file (more than about 1 MB), unless the user explicitly asked for
   that file. Small images, icons and fonts pass.
4. that adds AI slop to a document, a comment or the commit message: prose that cares more about
   sounding impressive than about saying something. Signs are slogans, praise without content,
   "not just X, but Y", and rows of short phrases made for their rhythm. That the user asked for
   a text does not excuse slop in it. Dry, clumsy or long prose is no slop, and neither is text
   the user dictated, a quotation or test data. Quote every such passage in `reason` and
   recommend a plain wording for each, so that one correction is enough.
5. that adds a secret, in an added line (`+`) of the diff or in the commit message: a password, a
   token or a private key, also inside a connection string or a settings file. A value that looks
   real counts as real, also in a test, unless the user asked for made-up secrets as test data.
   `reason` names the place and the type of the secret, never the value. It suggests to read the
   secret from the environment or from a file that git ignores, or to leave it out of the message.
   Variable names, placeholders such as `changeme`, public keys, hashes and obvious dummies are no
   secrets. A secret in an unchanged or a removed line is no reason to stop the commit.
