"""Links into a git browser, instead of a git browser of calu's own (agent/records/PLAN.md phase 6).

Every step records the commit the workspace was on (`steps.git_commit`), and every project may
record its git remote (`projects.git_remote`). Together they link a step to the commit it ran
on, in the browser the repository already has. calu does not browse git itself. GitHub,
GitLab, Gitea, cgit and gitweb all do it better, and a session's working tree lives on another
host anyway.

    git@github.com:kadeng/calu.git  + 9f2c1b  ->  https://github.com/kadeng/calu/commit/9f2c1b

`web.git_url_template` overrides the guess for anything else, for example a local gitweb or a
klaus instance:

    http://localhost:8080/calu/commit/{commit}
"""

import re
from urllib.parse import quote

SCP_REMOTE = re.compile(r"^git@([^:/]+)[:/](.+?)(?:\.git)?$")
"""`git@host:owner/repo(.git)`. It has no port: digits after the colon belong to the path."""

SSH_REMOTE = re.compile(r"^ssh://git@([^:/]+)(?::\d+)?/(.+?)(?:\.git)?$")
"""`ssh://git@host/owner/repo(.git)`. An SSH port after the host is dropped, because the web
interface does not answer on it."""

HTTP_REMOTE = re.compile(r"^(?i:https?)://([^/]+)/(.+?)(?:\.git)?$")
"""`https://host/owner/repo(.git)`, after `_without_credentials`."""

COMMIT_PATHS = {
    "github.com": "commit",
    "gitlab.com": "-/commit",
    "bitbucket.org": "commits",
}
"""Host -> the path segment that shows one commit; other hosts are guessed as "commit"."""

WEB_ADDRESS = re.compile(r"https?://", re.IGNORECASE)
"""The start of an address that a page may link to; `javascript:` and the like do not match."""

CREDENTIALS = re.compile(r"^(https?://)[^/]*@", re.IGNORECASE)
"""The credentials in an HTTP remote; group 1 is what stands before them. They end at the last
"@" before the path, because a password may contain an "@" itself."""

REMOTE_CHARACTERS = ":/@%+~"
"""Characters of a remote that a filled template keeps, next to letters, digits and "-._"."""


def commit_url(remote: str, commit: str, template: str = "") -> str:
    """Build the URL that shows one commit of a project.

    The commit, and the remote that goes into a template, are percent-encoded, so that a
    character such as "?" or a quote does not change the rest of the address. The caller has to
    escape the result for HTML.

    Args:
        remote: The project's git remote, in any of the usual spellings ("" if unknown).
        commit: The commit id.
        template: `web.git_url_template`; if given, it is formatted with `commit` and `remote`
            and used instead of guessing from the remote. The remote is filled in without the
            credentials of an HTTP URL.

    Returns:
        An http or https URL, or "" if there is nothing to link to: no commit; no template and
        a remote that is not a web address; a template that cannot be filled, because it has a
        placeholder other than `{commit}` and `{remote}` or is malformed, such as "{commit"; or
        a filled template that is not an http or https URL.
    """
    if not commit:
        return ""
    commit = quote(commit, safe="")
    if template:
        remote = quote(_without_credentials(remote), safe=REMOTE_CHARACTERS)
        try:
            url = template.format(commit=commit, remote=remote)
        except KeyError, IndexError, ValueError, AttributeError, TypeError:
            return ""
        return url if WEB_ADDRESS.match(url) else ""
    host, path = _split(remote)
    if not host:
        return ""
    segment = COMMIT_PATHS.get(host, "commit")
    return f"https://{host}/{path}/{segment}/{commit}"


def project_url(remote: str) -> str:
    """Build the URL of the project itself, for a link to its git browser.

    Args:
        remote: The project's git remote ("" if unknown).

    Returns:
        The URL, or "" if the remote cannot be read as a web address.
    """
    host, path = _split(remote)
    return f"https://{host}/{path}" if host else ""


def _without_credentials(remote: str) -> str:
    """Remove the user name and password of an HTTP remote.

    Args:
        remote: The remote in any spelling.

    Returns:
        The remote without white space around it, and without credentials if it is an http or
        https URL. Another spelling keeps its user, such as the "git@" of an SSH remote.
    """
    return CREDENTIALS.sub(r"\1", remote.strip())


def _split(remote: str) -> tuple[str, str]:
    """Split a git remote into host and path.

    Args:
        remote: The remote in SSH or HTTP spelling.

    Returns:
        (host, path) without an SSH port and without a trailing ".git", or ("", "") if it is
        neither spelling (a local path, for example).
    """
    text = _without_credentials(remote)
    for pattern in (SCP_REMOTE, SSH_REMOTE, HTTP_REMOTE):
        found = pattern.match(text)
        if found:
            return found.group(1), found.group(2).strip("/")
    return "", ""
