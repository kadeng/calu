"""Links into the project's own git browser (`calu.web.git`)."""

import pytest

pytest.importorskip("starlette", reason="the web interface's packages are missing: uv sync")

from calu.web.git import commit_url, project_url

SPELLINGS = [
    ("git@github.com:kadeng/calu.git", "github.com", "kadeng/calu"),
    ("git@github.com:kadeng/calu", "github.com", "kadeng/calu"),
    ("ssh://git@github.com/kadeng/calu.git", "github.com", "kadeng/calu"),
    ("https://github.com/kadeng/calu.git", "github.com", "kadeng/calu"),
    ("https://github.com/kadeng/calu", "github.com", "kadeng/calu"),
    # Credentials in the URL are dropped rather than linked to.
    ("https://someone:token@github.com/kadeng/calu.git", "github.com", "kadeng/calu"),
    # A self-hosted instance with a path of its own.
    ("git@git.example.com:team/group/thing.git", "git.example.com", "team/group/thing"),
]


@pytest.mark.parametrize(("remote", "host", "path"), SPELLINGS)
def test_a_remote_in_any_usual_spelling_becomes_a_project_link(
    remote: str, host: str, path: str
) -> None:
    """Every spelling of a remote leads to the same web address.

    Args:
        remote: The remote as git writes it.
        host: The host it should link to.
        path: The path it should link to.
    """
    assert project_url(remote) == f"https://{host}/{path}"


def test_the_commit_path_follows_the_host() -> None:
    """GitHub, GitLab and Bitbucket spell "one commit" differently."""
    assert commit_url("git@github.com:kadeng/calu.git", "9f2c1b") == (
        "https://github.com/kadeng/calu/commit/9f2c1b"
    )
    assert commit_url("git@gitlab.com:kadeng/calu.git", "9f2c1b") == (
        "https://gitlab.com/kadeng/calu/-/commit/9f2c1b"
    )
    assert commit_url("https://bitbucket.org/kadeng/calu.git", "9f2c1b") == (
        "https://bitbucket.org/kadeng/calu/commits/9f2c1b"
    )
    # An unknown host is guessed as "commit", which is what Gitea and cgit use.
    assert commit_url("git@git.example.com:team/thing.git", "9f2c1b") == (
        "https://git.example.com/team/thing/commit/9f2c1b"
    )


def test_a_template_wins_over_the_guess_and_never_raises() -> None:
    """`web.git_url_template` is for everything the guess does not cover."""
    template = "http://localhost:8080/calu/commit/{commit}"
    assert commit_url("git@github.com:kadeng/calu.git", "9f2c1b", template) == (
        "http://localhost:8080/calu/commit/9f2c1b"
    )
    # The remote is available to the template as well.
    assert commit_url("https://example.com/x/y", "abc", "{remote}#{commit}") == (
        "https://example.com/x/y#abc"
    )
    # A template with a placeholder calu does not fill must not break the page.
    assert commit_url("git@github.com:kadeng/calu.git", "9f2c1b", "{nonsense}/{commit}") == ""
    assert commit_url("git@github.com:kadeng/calu.git", "9f2c1b", "{}/{commit}") == ""


def test_nothing_to_link_to_is_an_empty_string_not_a_broken_link() -> None:
    """Every page asks for these links, so they have to answer for a project without a remote."""
    assert commit_url("", "9f2c1b") == ""  # no remote and no template
    assert commit_url("git@github.com:kadeng/calu.git", "") == ""  # no commit
    assert commit_url("", "") == ""
    # A local path or a remote calu cannot read is not a web address.
    for remote in ("/srv/git/calu.git", "../calu", "file:///srv/git/calu.git", "  "):
        assert project_url(remote) == ""
        assert commit_url(remote, "9f2c1b") == ""


def test_the_ssh_port_of_a_remote_is_not_part_of_the_web_address() -> None:
    """Only the `ssh://` form has a port; in the scp form a number is the owner's name."""
    remote = "ssh://git@git.example.org:2222/owner/repo.git"
    assert project_url(remote) == "https://git.example.org/owner/repo"
    assert commit_url(remote, "9f2c1b") == "https://git.example.org/owner/repo/commit/9f2c1b"
    assert commit_url("ssh://git@gitlab.com:22/2222/repo", "9f2c1b") == (
        "https://gitlab.com/2222/repo/-/commit/9f2c1b"
    )
    assert project_url("git@git.example.org:2222/repo.git") == "https://git.example.org/2222/repo"


@pytest.mark.parametrize("template", ["{commit", "{commit:d}", "{commit.x}", "{commit[a]}"])
def test_a_malformed_template_gives_no_link(template: str) -> None:
    """A template that `str.format` cannot fill is answered with "" instead of an exception.

    Args:
        template: The setting `web.git_url_template`.
    """
    assert commit_url("git@github.com:kadeng/calu.git", "9f2c1b", template) == ""


@pytest.mark.parametrize(
    ("remote", "template"),
    [
        ("git@example.com:x/y.git", "{remote}#{commit}"),
        ("git@example.com:x/y.git", "javascript:alert('{commit}')"),
        ("javascript:alert(1)", "{remote}//{commit}"),
        ("git@example.com:x/y.git", "/browser/{commit}"),
    ],
)
def test_only_a_web_address_becomes_a_link(remote: str, template: str) -> None:
    """The remote and the template come from the database, and the page links to the result.

    Args:
        remote: The project's git remote.
        template: The setting `web.git_url_template`.
    """
    assert commit_url(remote, "9f2c1b", template) == ""


def test_what_is_filled_in_cannot_change_the_rest_of_the_address() -> None:
    """A commit or a remote with characters of a URL's syntax stays one part of the address."""
    template = "HTTP://localhost/show?repo={remote}&id={commit}"
    assert commit_url("git@example.com:x/y.git", "9f2c1b", template) == (
        "HTTP://localhost/show?repo=git@example.com:x/y.git&id=9f2c1b"
    )
    assert commit_url('x&id=1"', "a/b?c#d", template) == (
        "HTTP://localhost/show?repo=x%26id%3D1%22&id=a%2Fb%3Fc%23d"
    )
    assert commit_url("git@github.com:x/y.git", "a?b") == "https://github.com/x/y/commit/a%3Fb"


@pytest.mark.parametrize(
    ("remote", "shown"),
    [
        ("https://someone:token@example.com/x/y", "https://example.com/x/y"),
        ("HTTPS://someone:token@example.com/x/y", "HTTPS://example.com/x/y"),
        (" https://someone:token@example.com/x/y\n", "https://example.com/x/y"),
        ("https://someone:to@ken@example.com/x/y", "https://example.com/x/y"),
        ("http://token@example.com:3000/x/y", "http://example.com:3000/x/y"),
        # An "@" in the path is not the end of credentials.
        ("https://example.com/x@1/y", "https://example.com/x@1/y"),
        ("https://someone:token@example.com/x@1/y", "https://example.com/x@1/y"),
    ],
)
def test_no_link_contains_the_credentials_of_the_remote(remote: str, shown: str) -> None:
    """A token in the remote's URL must not reach a page or another server.

    Args:
        remote: The project's git remote.
        shown: The remote as a template gets it.
    """
    assert commit_url(remote, "abc", "{remote}/commit/{commit}") == f"{shown}/commit/abc"
    assert commit_url(remote, "abc", "https://b.test/?r={remote}&c={commit}") == (
        f"https://b.test/?r={shown}&c=abc"
    )
    # Without a template the address is guessed from the remote, always with https.
    guessed = "https://" + shown.partition("://")[2]
    assert project_url(remote) == guessed
    assert commit_url(remote, "abc") == f"{guessed}/commit/abc"
