# Contract: the issue flow — filing issues

Read on demand, before filing or editing an issue; extends the contract `issues`. Each rule: claim, how it is enforced, and the records that hold its reasons.

## I2. Every issue follows a form in `.github/ISSUE_TEMPLATE/`

- Forms: Ask, Chore, Phase, Proposal, Bug report. caliper ships no `config.yml`, so the web UI also offers a blank issue, unless the repo's own `.github/ISSUE_TEMPLATE/config.yml` sets `blank_issues_enabled: false`.
- An issue says what is wanted and how to tell it is done.
- An agent filing from the CLI bypasses the form, so its body uses the form's headings in order (`### Ask`, `### Done when`, `### Record`, …) and applies the form's label.
- **Record:** caliper/issues D017
- **Enforced by:** the forms in the web UI; nothing for a blank issue or a CLI-filed one.

## I3. The build is planned as phases: parent issues with ordered sub-issues

- A phase is an issue filed with the Phase form by someone with write access, titled `Phase <n>: <name>`. An open issue labelled `phase` that someone else filed is not a phase: `next` passes over it and names it in the skip list, with how to remove the label. A phase's issues are its sub-issues, in the order they are built. A "blocked by" link marks an issue that needs another one done first, and each phase is blocked by the one before it.
- The next issue to work on is what `caliper issue next` returns, the first there is of these, its `from` saying which:
  - `urgent`: a free open issue of Priority `P0`, by number, in a phase or not.
  - `phase`: in the lowest open phase that has an open sub-issue, the first free one, in order; never one of a later phase.
  - `unphased`: the first free open issue outside any phase, by Priority and then number, those with no Priority last.
- An issue is free when it has no open blocker and is not held by another session (a claim that is not `yours`, or a branch with no claim). When an issue was split (E9), `next` returns the first free one of its open sub-issues. If no P0 is free, or none of the phase's issues, the open blockers they name from outside come before the next step, one level deep, those in a later phase too; a phase is never one of them, and a piece of a blocked issue waits as that issue does. When nothing is free, `next` is null.
- An issue of another repo, linked as a sub-issue or a blocker, is named with its repo, `<owner>/<repo>#<n>`, and never returned; an open one still blocks, and keeps the issue or the phase it is in open.
- The skip list says why each issue looked at was passed over. The claim of a held issue names its holder's state (E4), and a gone holder's entry says how to take it over; an issue held by a branch with no claim names no state. A phase with no open sub-issue is passed over, to be closed, or planned when it never had one.
- An issue needs no phase: asks whose order matters are planned in one, and a chore, a bug or a release's issue may stay outside. Every reply of `next` lists the open issues outside any phase in `unphased`, a split one standing for its pieces.
- `next` returns only what people with write access filed or took in. An outsider's open issue is listed in `triage` and never returned, whatever its Priority or what it blocks: to accept it, someone with write access puts it in a phase with `issue place`, or makes it a sub-issue of an issue of theirs; otherwise it is closed.
- An issue filed for a planned phase uses its form's headings (I2), is put in its place with `caliper issue place`, and gets its "blocked by" links. `caliper issue place <n> --phase <phase> [--before <issue>]` makes any open issue, a chore or a bug too, a sub-issue of an open phase, last or before the sub-issue named, takes it out of the phase it was in, and syncs the board (E3); when that sync fails, the reply is still `ok`, with the refusal in its `board`. It refuses a phase, and a piece of a split issue, which is in a phase through the issue it is a piece of. Running it again is safe, and finishes a run that was cut short. The agent files a phase with `caliper phase new`, and reorders the phases with `caliper phase move`.
- `caliper phase new [--before <phase>]` takes the phase as JSON on standard input, `{"name", "goal", "done_when"}`, files it with the Phase form's headings, `### Goal` and `### Done when`, and the label `phase`, with no Priority or Size, as a phase needs neither (E3), and puts it last, or before the phase named by its issue number. `caliper phase move <phase> [--before <phase>]` moves an open phase the same way. Both deal the numbers the open phases have between them out in the new order, so a phase in its place is not renamed, and no two open phases share a number meanwhile; they make each open phase blocked by the one before it and by no other open phase, and sync the board (E3). Closed phases, and links to anything but an open phase, are left as they are. They change only what differs. A command that was cut short says in its hint how to finish it; the order is then the one asked for, but the numbers may skip one, as they order the phases and count nothing. When the board's sync fails, the reply is still `ok`, with the refusal in its `board`. And `new` refuses a name an open phase has.
- The `finish` of a phase's last open sub-issue closes the phase (E9).
- **Record:** caliper/issues D011, D012, D018, D028, D029
- **Enforced by:** what `next`, `phase` and `place` do, and that an outsider's phase, claim or issue does not steer `next` — caliper's tests. The rest — nothing (judgement).
