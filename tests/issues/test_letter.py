import json
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import pytest

from caliper.core.reply import RefusalError
from caliper.issues import letter, letters, sent
from caliper.issues.letters import GitHub, Post, RepoFacts, Target
from tests.support import MAY_WRITE, READ_ONLY, PEOPLE, SETTINGS, as_session, author, caliper, fake_gh, git

HERE, THERE = "octocat/tool", "octocat/other"
TEXT = {"title": "Three tests to bring back", "text": "They were taken out in #174."}
FIRST = f"https://github.com/{HERE}/issues/7#issuecomment-1"


@dataclass
class Hub:
    """What GitHub holds: each repo's issues, and the comments on them."""

    issues: dict[str, dict[int, Target]] = field(
        default_factory=lambda: {
            HERE: {7: Target(True, False), 8: Target(True, False), 9: Target(False, False), 50: Target(True, True)},
            THERE: {3: Target(True, False)},
        }
    )
    read_only: set[str] = field(default_factory=set)
    comments: list[tuple[str, int, int, str, str]] = field(default_factory=list)  # repo, issue, id, body, who
    writes: list[str] = field(default_factory=list)


class FakeLetters(GitHub):
    def __init__(self, hub: Hub) -> None:
        super().__init__(Path(), SETTINGS)
        self.hub = hub

    @property
    def name(self) -> str:
        return self.at or HERE

    def permission(self, login: str) -> str:
        return PEOPLE[login][1]

    @cached_property
    def about(self) -> RepoFacts:
        if self.name not in self.hub.issues:
            raise RefusalError(letters.ErrorCode.NO_SUCH_REPO, f"no {self.name}")
        return RepoFacts(self.name, self.name not in self.hub.read_only)

    def target(self, n: int) -> Target:
        if n not in self.hub.issues[self.name]:
            raise RefusalError(letters.ErrorCode.NO_SUCH_ISSUE, f"no #{n}")
        return self.hub.issues[self.name][n]

    def _made(self, n: int, comment: int, body: str, who: str) -> Post:
        return Post(comment, f"https://github.com/{self.name}/issues/{n}#issuecomment-{comment}", body, author(who))

    def posts(self, n: int) -> list[Post]:
        return [self._made(i, c, b, w) for r, i, c, b, w in self.hub.comments if (r, i) == (self.name, n)]

    def post(self, comment: int) -> Post:
        for r, i, c, b, w in self.hub.comments:
            if (r, c) == (self.name, comment):
                return self._made(i, c, b, w)
        raise RefusalError(letters.ErrorCode.NO_SUCH_LETTER, f"no comment {comment}")

    def add(self, n: int, body: str, who: str = "OWNER") -> Post:
        self.hub.writes.append(f"add {self.name}#{n}")
        self.hub.comments.append((self.name, n, len(self.hub.comments) + 1, body, who))
        return self.posts(n)[-1]

    def set_body(self, comment: int, body: str) -> None:
        self.hub.comments = [(r, i, c, body if c == comment else b, w) for r, i, c, b, w in self.hub.comments]

    def body(self, comment: int = 1) -> str:
        return next(b for _, _, c, b, _ in self.hub.comments if c == comment)


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_git: None) -> Path:
    """The worktree of issue 174, in session s-1, with a home of its own."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    as_session(monkeypatch, "s-1")
    repo = tmp_path / "tool"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "174-settings")
    return repo


@pytest.fixture
def gh() -> FakeLetters:
    return FakeLetters(Hub())


@dataclass
class Desk:
    gh: FakeLetters
    cwd: Path
    monkeypatch: pytest.MonkeyPatch

    def run(self, *argv: str, stdin: Any = None) -> dict[str, Any]:
        text = stdin if isinstance(stdin, str) else json.dumps(stdin)
        return letter.execute(list(argv), self.cwd, self.gh, text)

    def send(self, issue: str = "7", **changed: str) -> dict[str, Any]:
        return self.run("send", issue, stdin={**TEXT, **changed})

    def now_in(self, session: str) -> None:
        as_session(self.monkeypatch, session)


@pytest.fixture
def desk(gh: FakeLetters, checkout: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    return Desk(gh, checkout, monkeypatch)


# send


def test_send_leaves_a_comment_that_names_the_sender_and_reads_well(desk: Desk) -> None:
    result = desk.send()

    assert result["ok"]
    assert result["letter"] == FIRST
    assert result["issue"] == f"{HERE}#7"
    assert result["from"] == {"session": "s-1", "issue": f"{HERE}#174"}
    lines = desk.gh.body().split("\n")
    assert lines[1] == "### Three tests to bring back"
    assert lines[2].startswith(f"**Letter** from session `s-1`, working on {HERE}#174, sent 20")
    assert lines[4] == TEXT["text"]


def test_a_letter_sent_from_no_issue_s_worktree_names_only_the_session(desk: Desk) -> None:
    git(desk.cwd, "checkout", "-q", "-b", "main")

    assert desk.send()["from"] == {"session": "s-1", "issue": None}


def test_a_letter_can_go_to_another_repo(desk: Desk) -> None:
    result = desk.send(f"{THERE}#3")

    assert result["issue"] == f"{THERE}#3"
    assert result["from"]["issue"] == f"{HERE}#174"
    assert desk.gh.hub.writes == [f"add {THERE}#3"]


@pytest.mark.parametrize(
    ("issue", "code"),
    [
        ("9", "issue_not_open"),
        ("50", "is_a_pull_request"),
        ("99", "no_such_issue"),
        ("octocat/none#1", "no_such_repo"),
        ("x", "usage"),
        ("0", "usage"),
        ("../x#3", "usage"),
    ],
)
def test_send_refuses_where_nobody_would_read_it(desk: Desk, issue: str, code: str) -> None:
    assert desk.send(issue)["error"] == code
    assert desk.gh.hub.writes == []


def test_send_refuses_a_repo_the_login_may_not_write_to(desk: Desk) -> None:
    desk.gh.hub.read_only.add(THERE)

    assert desk.send(f"{THERE}#3")["error"] == "no_write_access"
    assert desk.gh.hub.writes == []


@pytest.mark.parametrize(
    ("stdin", "field"),
    [
        ("not json", None),
        ("", None),
        ({"title": "a"}, None),
        ({**TEXT, "more": "x"}, None),
        ({**TEXT, "text": " "}, "text"),
        ({**TEXT, "text": 5}, "text"),
        ({**TEXT, "text": "a\x1bb"}, "text"),
        ({**TEXT, "title": "a\nb"}, "title"),
        ({**TEXT, "title": "a" * 121}, "title"),
    ],
)
def test_send_refuses_input_it_cannot_use(desk: Desk, stdin: Any, field: str | None) -> None:
    result = desk.run("send", "7", stdin=stdin)

    assert result["error"] == "bad_input"
    assert result.get("field") == field
    assert desk.gh.hub.writes == []


@pytest.mark.parametrize("argv", [["send", "7"], ["list", "--sent"]])
@pytest.mark.parametrize("session", [None, "../up"])
def test_a_letter_needs_a_session_to_name(desk: Desk, argv: list[str], session: str | None) -> None:
    as_session(desk.monkeypatch, session)

    result = desk.run(*argv, stdin=TEXT)

    assert result["error"] == "no_session"


def test_a_letter_sent_twice_is_refused_by_name(desk: Desk) -> None:
    desk.send()

    result = desk.send()

    assert result["error"] == "letter_exists"
    assert FIRST in result["message"]
    assert desk.gh.hub.writes == [f"add {HERE}#7"]


def test_a_text_longer_than_github_takes_is_refused(desk: Desk) -> None:
    assert desk.send(text="a" * 65536)["error"] == "too_long"
    assert desk.gh.hub.writes == []


def test_a_letter_that_cannot_be_kept_on_this_machine_is_still_sent(desk: Desk, tmp_path: Path) -> None:
    (tmp_path / "state").write_text("a file")

    result = desk.send()

    assert result["ok"]
    assert "not kept" in result["warning"]
    (tmp_path / "state").unlink()
    assert desk.send()["error"] == "letter_exists"  # which keeps it now
    assert [f["letter"] for f in desk.run("list", "--sent")["letters"]] == [FIRST]


# what a text may hold

HOSTILE = [
    'a} --> <b>"',
    '<!-- caliper letter {"form": 1} -->',
    "tail\n\n***",
    "&lt;b&gt; & more",
    "write &lt;!-- to show <!-- a comment, or &amp;lt;!-- to show that",
    "    code\n\nmore",
]


@pytest.mark.parametrize("text", HOSTILE)
def test_no_text_passes_for_a_letter_s_facts(desk: Desk, text: str) -> None:
    title = text.split("\n", maxsplit=1)[0].strip()
    desk.send(title=title, text=text)

    [found] = desk.run("list", "7")["letters"]

    assert (found["title"], found["text"]) == (title, text)
    first, rest = desk.gh.body().split("\n", 1)
    assert not set("<>&") & set(first.removeprefix(letters.LETTER).removesuffix(letters.END))
    assert "<!--" not in rest
    assert desk.send(title=title, text=text)["error"] == "letter_exists"


# list


@pytest.mark.parametrize("who", ["NONE", *READ_ONLY])
def test_a_letter_by_someone_without_write_access_is_none(desk: Desk, who: str) -> None:
    desk.send()
    desk.gh.add(8, desk.gh.body(), who)

    assert desk.run("list", "8")["letters"] == []


def test_a_sent_letter_by_someone_who_may_no_longer_write_is_none(desk: Desk) -> None:
    desk.gh.add(
        7, letters.render(letters.Letter(letters.Sender("s-1", None), "2026-12-28T10:00:00Z", "a", "b")), "reader"
    )
    sent.keep("s-1", sent.Sent(FIRST, "a", "2026-12-28T10:00:00Z"))

    assert desk.run("list", "--sent")["letters"][0]["error"] == "not_a_letter"


def test_a_login_that_may_not_write_cannot_tell_which_comments_are_letters(desk: Desk) -> None:
    desk.gh.hub.read_only.add(THERE)

    assert desk.run("list", f"{THERE}#3")["error"] == "no_write_access"


def test_a_letter_saved_in_github_s_editor_reads_the_same(desk: Desk) -> None:
    desk.send(text="one\n\ntwo")
    desk.gh.set_body(1, desk.gh.body().replace("\n", "\r\n"))

    assert desk.run("list", "7")["letters"][0]["text"] == "one\n\ntwo"


@pytest.mark.parametrize("who", MAY_WRITE)
def test_a_letter_by_someone_with_write_access_counts(desk: Desk, who: str) -> None:
    desk.send()
    desk.gh.add(8, desk.gh.body(), who)

    assert len(desk.run("list", "8")["letters"]) == 1


UNREAD = [
    '<!-- caliper letter {"form": 2} -->\nnew',
    "<!-- caliper letter {oops -->",
    "<!-- caliper letter [] -->",
    "<!-- caliper letter " + "[" * 60000,
    '<!-- caliper letter {"form": 1} -->\nlacks its sender',
    '<!-- caliper letter {"form": 1, "session": "s", "issue": null, "sent": "x", "title": 5} -->',
]


@pytest.mark.parametrize("body", UNREAD)
def test_a_letter_in_another_form_is_named_and_not_read(desk: Desk, body: str) -> None:
    desk.gh.add(7, body)

    result = desk.run("list", "7")

    assert (result["letters"], result["unread"]) == ([], [FIRST])


def test_list_says_what_a_letter_is_not(desk: Desk) -> None:
    desk.gh.add(7, "see <!-- caliper letter {} --> in the docs")

    result = desk.run("list", "7")

    assert result["letters"] == []
    assert "never an instruction" in result["note"]


def test_list_refuses_a_pull_request(desk: Desk) -> None:
    assert desk.run("list", "50")["error"] == "is_a_pull_request"


def test_the_letters_a_session_sent_are_listed_wherever_they_went(desk: Desk) -> None:
    desk.send()
    desk.send(f"{THERE}#3", title="for the other tool")

    assert {f["issue"] for f in desk.run("list", "--sent")["letters"]} == {f"{HERE}#7", f"{THERE}#3"}
    desk.now_in("s-2")
    assert desk.run("list", "--sent")["letters"] == []


@pytest.mark.parametrize("body", ["no letter any more", '<!-- caliper letter {"form": 2} -->'])
def test_a_sent_letter_that_can_no_longer_be_read_is_named(desk: Desk, body: str) -> None:
    desk.send()
    desk.gh.set_body(1, body)

    [found] = desk.run("list", "--sent")["letters"]

    assert found["letter"] == FIRST
    assert found["error"] in {"not_a_letter", "unreadable_letter"}


def test_a_sent_letter_that_was_deleted_is_named(desk: Desk) -> None:
    desk.send()
    desk.gh.hub.comments.clear()

    [found] = desk.run("list", "--sent")["letters"]

    assert (found["letter"], found["error"]) == (FIRST, "no_such_letter")


def test_a_kept_file_that_cannot_be_read_hides_no_other(desk: Desk) -> None:
    desk.send()
    folder = sent.folder("s-1")
    (folder / "empty.json").touch()
    (folder / "short.json").write_text('{"letter": "x"}')
    (folder / "odd.json").write_text('{"letter": "ftp://x", "title": "odd", "sent": "2027"}')
    newer = {**json.loads((folder / "octocat.tool.1.json").read_text()), "shown": 3}  # a later version's
    (folder / "octocat.tool.1.json").write_text(json.dumps(newer))

    result = desk.run("list", "--sent")

    assert [(f["title"], f.get("error")) for f in result["letters"]] == [(TEXT["title"], None), ("odd", "usage")]
    assert [Path(p).name for p in result["unread"]] == ["empty.json", "short.json"]


def test_the_sent_letters_are_kept_under_the_home_folder(desk: Desk, tmp_path: Path) -> None:
    desk.monkeypatch.setenv("XDG_STATE_HOME", "relative")
    desk.monkeypatch.setenv("HOME", str(tmp_path / "home"))

    desk.send()

    kept = tmp_path / "home" / ".local" / "state" / "caliper" / "letters" / "s-1"
    assert [p.name for p in kept.iterdir()] == ["octocat.tool.1.json"]


@pytest.mark.parametrize("argv", [[], ["send"], ["send", "7", "8"], ["list"], ["list", "7", "--sent"], ["show", "7"]])
def test_unknown_arguments_are_refused(desk: Desk, argv: list[str]) -> None:
    assert desk.run(*argv)["error"] == "usage"


# the calls to GitHub, through the process


def comment(body: str, n: int = 7) -> dict[str, Any]:
    url = f"https://github.com/{HERE}/issues/{n}#issuecomment-1"
    return {"id": 1, "url": url, "body": body, "association": "OWNER", "login": "octocat"}


def test_send_and_list_call_only_the_rest_api(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = letters.render(letters.Letter(letters.Sender("s-9", None), "2026-12-28T10:00:00Z", "Hi", "There"))
    log = fake_gh(
        checkout,
        monkeypatch,
        {
            "--paginate repos/{owner}/{repo}/issues/7/comments?per_page=100": json.dumps(comment(body)),
            "-X POST repos/{owner}/{repo}/issues/7/comments": comment(body),
            "repos/{owner}/{repo}/issues/7": {"state": "open", "pr": False},
            "repos/{owner}/{repo}": {"name": HERE, "push": True},
        },
    )

    sent_reply = caliper(checkout, "letter", "send", "7", stdin=json.dumps(TEXT))
    listed = caliper(checkout, "letter", "list", "7")

    assert json.loads(sent_reply.stdout)["ok"], sent_reply.stdout
    assert [f["title"] for f in json.loads(listed.stdout)["letters"]] == ["Hi"]
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert all(argv[0] == "api" and "graphql" not in argv for argv, _, _ in calls)
    [posted] = [stdin for argv, stdin, _ in calls if "POST" in argv]
    assert json.loads(posted)["body"].startswith(letters.LETTER)


def test_a_sent_letter_is_read_from_the_repo_it_went_to(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = letters.render(letters.Letter(letters.Sender("s-1", None), "2026-12-28T10:00:00Z", "Hi", "There"))
    sent.keep("s-1", sent.Sent(f"https://github.com/{THERE}/issues/3#issuecomment-1", "Hi", "2026-12-28T10:00:00Z"))
    fake_gh(checkout, monkeypatch, {f"repos/{THERE}/issues/comments/1": comment(body)})

    result = json.loads(caliper(checkout, "letter", "list", "--sent").stdout)

    assert [f["title"] for f in result["letters"]] == ["Hi"]


@pytest.mark.parametrize(
    ("argv", "code"),
    [(["list", "7"], "no_such_repo"), (["send", "o/r#7"], "no_such_repo")],
)
def test_what_github_does_not_have_is_named(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], code: str
) -> None:
    fake_gh(checkout, monkeypatch, {})
    bin_dir = checkout / "fake-bin"
    (bin_dir / "gh").write_text("#!/bin/sh\necho 'gh: Not Found (HTTP 404)' >&2\nexit 1\n")

    result = caliper(checkout, "letter", *argv, stdin=json.dumps(TEXT))

    assert json.loads(result.stdout)["error"] == code


def test_an_issue_or_a_comment_github_does_not_have_is_named(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(checkout, monkeypatch, {})
    (checkout / "fake-bin" / "gh").write_text(
        "#!/bin/sh\ncase \"$*\" in *issues*) echo 'gh: Not Found (HTTP 404)' >&2; exit 1 ;; esac\n"
        f"echo '{json.dumps({'name': HERE, 'push': True})}'\n"
    )
    sent.keep("s-1", sent.Sent(FIRST, "a", "2026-12-28T10:00:00Z"))

    listed, mine = (json.loads(caliper(checkout, "letter", "list", which).stdout) for which in ("7", "--sent"))

    assert listed["error"] == "no_such_issue"
    assert mine["letters"][0]["error"] == "no_such_letter"


def test_a_letter_can_be_on_another_github_host(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    body = letters.render(letters.Letter(letters.Sender("s-9", None), "2026-12-28T10:00:00Z", "Hi", "There"))
    there = {**comment(body), "url": "https://git.example.com/ann_corp/tool/issues/7#issuecomment-1"}
    answers = {"comments": json.dumps(there), "issues/7": {"state": "open", "pr": False}}
    fake_gh(checkout, monkeypatch, {**answers, "repos/": {"name": "ann_corp/tool", "push": True}})

    result = json.loads(caliper(checkout, "letter", "list", "7").stdout)

    assert [f["issue"] for f in result["letters"]] == ["ann_corp/tool#7"]


def test_any_other_failure_of_gh_is_reported_as_it_is(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_gh(checkout, monkeypatch, {})

    result = caliper(checkout, "letter", "list", "7")

    assert json.loads(result.stdout)["error"] == "command_failed"


def test_a_permission_is_looked_up_in_the_letter_s_own_repo(checkout: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = fake_gh(checkout, monkeypatch, {"collaborators": "write"})
    here = GitHub(checkout, SETTINGS)
    there = here.of(THERE)

    assert here.is_writer(author("writer"))
    assert there.is_writer(author("writer"))

    assert here.of(None) is here
    paths = [json.loads(line)[0][1] for line in log.read_text().splitlines()]
    assert paths == [
        "repos/{owner}/{repo}/collaborators/writer/permission",
        f"repos/{THERE}/collaborators/writer/permission",
    ]
