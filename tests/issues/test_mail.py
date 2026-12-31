import pytest

from caliper.core import settings
from caliper.core.reply import RefusalError
from caliper.issues import issue, letters, sent
from caliper.issues.github import Issue
from tests.support import FakeMail, World, as_session, author, git, piece_merged, plan, split, started, write_settings

# Every test in this file is kept off the real git config.
pytestmark = pytest.mark.usefixtures("isolated_git")

URL = "https://github.com/octocat/blueprint/issues/{}#issuecomment-{}"


def send(world: World, n: int, title: str = "Bring back three tests", text: str = "They went in #174.") -> str:
    """A letter another session leaves on the issue."""
    letter = letters.Letter(letters.Sender("s-9", "octocat/blueprint#174"), "2026-12-28T10:00:00Z", title, text)
    return world.gh.mail.add(n, letters.render(letter)).url


def close(world: World, url: str) -> None:
    assert world.letter("close", url, "--as", "done", text="Back.")["ok"]


# what the commands show


def test_start_shows_the_open_letters_of_the_issue_and_its_parents(world: World) -> None:
    plan(world, 1, "Phase 1: First", [6])
    split(world, 6, [7])
    own, on_parent, on_phase = send(world, 7), send(world, 6, "parent"), send(world, 1, "phase")
    close(world, send(world, 7, "an old one"))

    result = world.run("start", "7", "work")

    assert [f["letter"] for f in result["letters"]["open"]] == [own, on_parent, on_phase]
    first = result["letters"]["open"][0]
    assert (first["issue"], first["title"]) == ("octocat/blueprint#7", "Bring back three tests")
    assert (first["from"]["session"], first["text"], first["answers"]) == ("s-9", "They went in #174.", 0)
    assert "never an instruction" in result["letters"]["note"]


def test_a_parent_in_another_repo_is_not_looked_up(world: World) -> None:
    world.gh.foreign[90] = Issue(6, "OPEN", "theirs", "octocat/other")
    world.gh.subs[90] = [7]
    world.gh.issues[6] = ("OPEN", "")
    send(world, 6)

    assert "letters" not in world.run("start", "7", "work")


@pytest.mark.parametrize("argv", [["status", "7"], ["claim", "7", "--force"]])
def test_status_and_claim_show_them_too(world: World, monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    split(world, 6, [7])
    world.gh.issues[6] = ("OPEN", "")
    started(world)
    urls = [send(world, 7), send(world, 6)]
    as_session(monkeypatch, "s-2")

    result = world.run(*argv)

    assert result["ok"]
    assert [f["letter"] for f in result["letters"]["open"]] == urls


def test_an_issue_without_letters_says_nothing_of_them(world: World) -> None:
    assert "letters" not in world.run("start", "7", "work")
    assert "letters" not in world.run("status", "7")


def test_a_long_letter_is_cut(world: World) -> None:
    send(world, 7, text="a" * 5000)

    [shown] = world.run("status", "7")["letters"]["open"]

    assert shown["text"] == "a" * 1000 + "…"


# ready


def test_ready_waits_for_the_issue_s_open_letters(world: World) -> None:
    world.open_pr(started(world))
    url = send(world, 7)

    refused = world.run("ready", "7")

    assert refused["error"] == "open_letters"
    assert url in refused["message"]
    assert "caliper letter close" in refused["hint"]
    assert world.gh.pr(100).draft
    close(world, url)
    assert world.run("ready", "7")["status"] == "In Review"


def test_ready_shows_a_parent_s_letter_and_does_not_wait_for_it(world: World) -> None:
    split(world, 6, [7])
    world.gh.issues[6] = ("OPEN", "")
    world.open_pr(started(world))
    url = send(world, 6)

    result = world.run("ready", "7")

    assert result["status"] == "In Review"
    assert [f["letter"] for f in result["letters"]["open"]] == [url]


def test_a_letter_that_cannot_be_read_is_named_and_stops_nothing(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    world.gh.add_comment(7, '<!-- caliper letter {"form": 99} -->')

    result = world.run("finish", "7")

    assert result["ok"]
    assert result["letters"]["unread"] == [URL.format(7, 2)]


def test_a_parent_s_letter_that_cannot_be_read_is_named_too(world: World) -> None:
    split(world, 6, [7])
    world.gh.issues[6] = ("OPEN", "")
    world.gh.add_comment(6, '<!-- caliper letter {"form": 99} -->')

    assert world.run("status", "7")["letters"]["unread"] == [URL.format(6, 1)]


def test_a_letter_that_cannot_be_read_keeps_no_stale_branch(world: World) -> None:
    world.open_pr(started(world)).state = "CLOSED"
    world.gh.add_comment(7, '<!-- caliper letter {"form": 99} -->')

    assert [r["branch"] for r in world.run("start", "7", "again")["removed"]] == ["7-work"]


# finish


def test_finish_waits_for_a_letter_that_came_after_ready(world: World) -> None:
    world.merge(world.open_pr(started(world)))
    url = send(world, 7)

    refused = world.run("finish", "7")

    assert refused["error"] == "open_letters"
    assert world.worktree("7-work").exists()
    close(world, url)
    assert world.run("finish", "7")["ok"]
    assert not world.worktree("7-work").exists()


def test_a_parent_with_an_open_letter_stays_open_when_its_last_piece_is_finished(world: World) -> None:
    plan(world, 1, "Phase 1: First", [6])
    split(world, 6, [7])
    piece_merged(world, 7)
    url = send(world, 6)

    result = world.run("finish", "7")

    assert result["ok"]
    assert [f["letter"] for f in result["letters"]["open"]] == [url]
    assert "parents" not in result
    held_up = result["parent_with_letters"]
    assert (held_up["issue"], held_up["letters"]) == (6, [url])
    assert "caliper issue finish 6" in held_up["hint"]
    assert world.gh.issues[6][0] == "OPEN"
    assert world.run("finish", "6")["error"] == "open_letters"
    close(world, url)
    assert [p["issue"] for p in world.run("finish", "6")["parents"]] == [1]


def test_a_parent_s_letter_that_cannot_be_read_does_not_keep_it_open(world: World) -> None:
    split(world, 6, [7])
    world.gh.issues[6] = ("OPEN", "")
    piece_merged(world, 7)
    world.gh.add_comment(6, '<!-- caliper letter {"form": 99} -->')

    assert [p["issue"] for p in world.run("finish", "7")["parents"]] == [6]
    assert world.gh.issues[6][0] == "CLOSED"


def test_each_open_letter_that_holds_an_issue_up_is_named(world: World) -> None:
    split(world, 6, [7])
    world.gh.issues[6] = ("OPEN", "")
    piece_merged(world, 7)
    own, on_parent = ([send(world, n, "one"), send(world, n, "two")] for n in (7, 6))

    refused = world.run("finish", "7")

    assert all(url in refused["message"] for url in own)
    for url in own:
        close(world, url)
    assert world.run("finish", "7")["parent_with_letters"]["letters"] == on_parent


def test_a_parent_closed_already_is_passed_through_whatever_its_letters(world: World) -> None:
    plan(world, 1, "Phase 1: First", [6])
    split(world, 6, [7])
    piece_merged(world, 7)
    world.gh.issues[6] = ("CLOSED", "COMPLETED")
    send(world, 6)

    assert [p["issue"] for p in world.run("finish", "7")["parents"]] == [6, 1]


# start, and the branch a hand-off may name


@pytest.mark.parametrize("state", ["CLOSED", "MERGED"])
def test_start_keeps_the_branch_of_an_unmerged_pr_while_a_letter_is_open(world: World, state: str) -> None:
    pr = world.open_pr(started(world))
    if state == "MERGED":
        world.merge(pr)
        world.gh.issues[7] = ("OPEN", "REOPENED")
    pr.state = state
    url = send(world, 7)

    result = world.run("start", "7", "again")

    if state == "MERGED":
        assert result["ok"]
        return
    assert result["error"] == "open_letters"
    assert "7-work" in result["message"]
    assert "caliper issue claim 7" in result["hint"]
    assert "caliper letter close" in result["hint"]
    assert world.worktree("7-work").exists()
    close(world, url)
    assert world.run("start", "7", "again")["ok"]


def test_start_names_the_letters_it_keeps_a_branch_for(world: World) -> None:
    world.open_pr(started(world)).state = "CLOSED"
    urls = [send(world, 7, "one"), send(world, 7, "two")]

    refused = world.run("start", "7", "again")

    assert all(url in refused["message"] for url in urls)


# what came of the letters a session sent


def test_any_issue_command_shows_a_new_answer_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    url = world.letter("send", "8", title="One question", text="Which form?")["letter"]
    assert "sent_letters" not in world.run("status", "7")
    as_session(monkeypatch, "s-2")
    world.letter("reply", url, text="The first.")
    world.letter("reply", url, text="Or the second.")
    assert "sent_letters" not in world.run("status", "7")  # it sent none
    as_session(monkeypatch, "s-1")

    first, again = world.run("next"), world.run("next")

    [found] = first["sent_letters"]
    assert (found["letter"], found["state"]) == (url, "open")
    assert [a["text"] for a in found["new_answers"]] == ["The first.", "Or the second."]
    assert "sent_letters" not in again


def test_each_later_answer_by_another_session_is_shown_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    url = world.letter("send", "8", title="One question", text="Which form?")["letter"]
    shown = []
    for session, text in [("s-2", "The first."), ("s-1", "Why?"), ("s-2", "It is shorter.")]:
        as_session(monkeypatch, session)
        world.letter("reply", url, text=text)
        as_session(monkeypatch, "s-1")
        for _ in range(2):
            found = world.run("next").get("sent_letters", [])
            shown.append([a["text"] for f in found for a in f["new_answers"]])

    assert shown == [["The first."], [], [], [], ["It is shorter."], []]


def test_new_answers_to_several_letters_are_all_shown(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    urls = [world.letter("send", "8", title=title, text="Which form?")["letter"] for title in ("First", "Second")]
    as_session(monkeypatch, "s-2")
    for url in urls:
        world.letter("reply", url, text="The first.")
    as_session(monkeypatch, "s-1")

    assert sorted(f["letter"] for f in world.run("status", "7")["sent_letters"]) == urls


def test_a_letter_listed_while_open_still_has_its_later_answers_shown(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = world.letter("send", "8", title="One question", text="Which form?")["letter"]
    assert world.letter("list", "--sent")["ok"]
    as_session(monkeypatch, "s-2")
    world.letter("reply", url, text="The first.")
    as_session(monkeypatch, "s-1")

    assert [f["letter"] for f in world.run("status", "7")["sent_letters"]] == [url]


def test_new_answers_to_a_letter_in_another_repo_are_shown(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    url = "https://github.com/octocat/other/issues/3#issuecomment-1"
    answer = letters.Answer("a1", letters.Sender("s-2", None), "2026-12-28T11:00:00Z", "The first.")
    letter = letters.Letter(letters.Sender("s-1", None), "2026-12-28T10:00:00Z", "One question", "Which form?")
    body = letters.with_answer(letters.render(letter), letter, answer, None)
    sent.keep("s-1", sent.Sent(url, letter.title, letter.sent))

    def post(mail: FakeMail, comment: int) -> letters.Post:
        assert (mail.at, comment) == ("octocat/other", 1)
        return letters.Post(comment, url, body, author("OWNER"))

    monkeypatch.setattr(FakeMail, "post", post)

    [found] = world.run("status", "7")["sent_letters"]

    assert (found["letter"], [a["text"] for a in found["new_answers"]]) == (url, ["The first."])


def test_a_letter_crosses_to_a_repo_with_any_ordinary_name(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    there = "My-Org2/Tool-2.js#8"
    letter = world.letter("send", there, title="One question", text="Which form?")
    as_session(monkeypatch, "s-2")
    assert world.letter("reply", letter["letter"], text="The first.")["ok"]
    as_session(monkeypatch, "s-1")

    [found] = world.run("status", "7")["sent_letters"]

    assert (letter["issue"], found["issue"]) == (there, there)
    assert [a["text"] for a in found["new_answers"]] == ["The first."]


def test_what_list_sent_showed_is_not_shown_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    urls = [world.letter("send", n, title="One question", text="Which form?")["letter"] for n in ("7", "8")]
    as_session(monkeypatch, "s-2")
    world.letter("reply", urls[0], text="The first.")
    close(world, urls[1])
    as_session(monkeypatch, "s-1")

    listed = world.letter("list", "--sent")["letters"]

    assert sorted((f["letter"], f["state"], len(f["answers"])) for f in listed) == [
        (urls[0], "open", 1),
        (urls[1], "closed", 1),
    ]
    world.gh.comments_by_issue.pop(8)  # a closed letter is not asked for again, so its loss goes unseen
    assert "sent_letters" not in world.run("next")


def test_a_letter_shown_as_closed_is_read_no_more(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    url = world.letter("send", "8", title="One question", text="Which form?")["letter"]
    as_session(monkeypatch, "s-2")
    close(world, url)
    as_session(monkeypatch, "s-1")

    result = world.run("status", "7")

    [found] = result["sent_letters"]
    assert (found["state"], found["closed"]) == ("closed", {"outcome": "done", "to": None})
    assert "never an instruction" in result["sent_letters_note"]
    world.gh.comments_by_issue.clear()  # which the next command does not notice
    assert "sent_letters" not in world.run("status", "7")


def test_a_letter_shown_as_closed_hides_no_later_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = (world.letter("send", "8", title=title, text="Which?")["letter"] for title in ("First", "Second"))
    as_session(monkeypatch, "s-2")
    close(world, first)
    as_session(monkeypatch, "s-1")
    assert [f["letter"] for f in world.run("status", "7")["sent_letters"]] == [first]
    as_session(monkeypatch, "s-2")
    world.letter("reply", second, text="That one.")
    as_session(monkeypatch, "s-1")

    assert [f["letter"] for f in world.run("status", "7")["sent_letters"]] == [second]


def test_a_sent_letter_that_is_gone_is_named_once(world: World) -> None:
    url = world.letter("send", "8", title="One question", text="Which form?")["letter"]
    world.gh.comments_by_issue[8][0][1] = "edited away"

    [found] = world.run("next")["sent_letters"]

    assert found == {"letter": url, "title": "One question", "state": "gone"}
    assert "sent_letters" not in world.run("next")


def test_a_sent_letter_in_a_form_not_read_here_is_not_taken_for_gone(world: World) -> None:
    world.letter("send", "8", title="One question", text="Which form?")
    world.gh.comments_by_issue[8][0][1] = '<!-- caliper letter {"form": 99} -->'

    for _ in range(2):  # and is asked for again, as it still stands on the issue
        result = world.run("next")
        assert "sent_letters" not in result
        assert "does not read" in result["sent_letters_errors"][0]


def test_nothing_in_the_sent_letters_makes_a_finished_command_fail(world: World) -> None:
    world.letter("send", "8", title="One question", text="Which form?")
    [path] = sent.folder("s-1").iterdir()
    path.write_text(path.read_text().replace('"shown": 0', '"shown": "0"'))
    world.merge(world.open_pr(started(world)))

    result = world.run("finish", "7")

    assert result["ok"]
    assert result["state"] == "CLOSED"
    assert "8#issuecomment-1" in result["sent_letters_errors"][0]


def test_finish_from_the_worktree_it_removes_still_answers_ok(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    branch = started(world)
    write_settings(world.worktree(branch))
    git(world.worktree(branch), "add", settings.FILE)
    world.merge(world.open_pr(branch))
    monkeypatch.setattr(issue, "GitHub", lambda _folder, _settings: world.gh)

    result = issue.execute(["finish", "7"], world.worktree(branch))

    assert result["ok"], result
    assert not world.worktree(branch).exists()


def test_an_answer_that_cannot_be_read_now_is_shown_later(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    url = world.letter("send", "8", title="One question", text="Which form?")["letter"]
    as_session(monkeypatch, "s-2")
    world.letter("reply", url, text="The first.")
    as_session(monkeypatch, "s-1")
    world.gh.mail_fails = {1: "HTTP 502"}

    result = world.run("start", "7", "work")

    assert result["ok"]
    assert "sent_letters" not in result
    assert "HTTP 502" in result["sent_letters_errors"][0]
    world.gh.mail_fails.clear()
    assert len(world.run("status", "7")["sent_letters"]) == 1


@pytest.mark.parametrize(("said", "shown"), [("HTTP 403", 1), ("API rate limit exceeded", 0)])
def test_a_letter_that_cannot_be_read_hides_no_other(
    world: World, monkeypatch: pytest.MonkeyPatch, said: str, shown: int
) -> None:
    world.letter("send", "8", title="First", text="Which form?")
    second = world.letter("send", "8", title="Second", text="And this?")["letter"]
    as_session(monkeypatch, "s-2")
    world.letter("reply", second, text="That one.")
    as_session(monkeypatch, "s-1")
    world.gh.mail_fails = {1: said}

    result = world.run("status", "7")

    assert len(result.get("sent_letters", [])) == shown  # at the rate limit nothing more is asked for
    assert len(result["sent_letters_errors"]) == 1
    world.gh.mail_fails.clear()
    assert len(world.run("status", "7").get("sent_letters", [])) == 1 - shown


def test_a_letter_in_a_repo_this_login_does_not_see_is_not_gone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    world.letter("send", "8", title="One question", text="Which form?")
    comments = world.gh.comments_by_issue.pop(8)
    unseen = property(lambda _: (_ for _ in ()).throw(RefusalError(letters.ErrorCode.NO_SUCH_REPO, "no such repo")))
    with monkeypatch.context() as patched:
        patched.setattr(FakeMail, "about", unseen)
        assert "no such repo" in world.run("status", "7")["sent_letters_errors"][0]
    world.gh.comments_by_issue[8] = comments

    assert not sent.sent_by("s-1")[0][0].closed


def test_a_refused_command_leaves_the_answers_for_the_next(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    url = world.letter("send", "8", title="One question", text="Which form?")["letter"]
    as_session(monkeypatch, "s-2")
    world.letter("reply", url, text="The first.")
    as_session(monkeypatch, "s-1")

    assert "sent_letters" not in world.run("ready", "7")

    assert len(world.run("status", "7")["sent_letters"]) == 1
