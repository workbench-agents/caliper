"""Set up the repo's project board (caliper's contract issues, E3): its fields, its views and its build order.

    caliper project sync [--dry-run]

sync makes the project match what this file describes, and changes only what differs, so a second run
changes nothing:
- each single-select field of SELECTS has its options, in their order: Status, and Priority and Size,
  which are created when missing; a missing option is added, an order that differs is put right, and
  every option keeps its id, so no item loses its value;
- each view of VIEWS exists, with its layout, filter and visible fields; a view is matched by name,
  and a view of another name is left as it is and listed in other_views;
- the items are in build order (I3): each phase, by the <n> of its title, with its sub-issues in their
  order, each followed by its own sub-issues (E9); then the other open issues, then the closed ones;
  pull requests, drafts and issues of other repos last, as they were. Only the items out of order move.

What the API cannot set is listed in `manual`, as a step in the web UI: a view's grouping is one.
With --dry-run, it reports what it would change and changes nothing.

Prints one JSON object: {"ok": true, ...} or {"ok": false, "error", "message", "hint"?}.
"""

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from caliper.issues import issue
from caliper.core import settings
from caliper.issues.issue import WRITERS

PHASE_LABEL = "phase"
PHASE_TITLE = re.compile(r"Phase (\d+): ")


@dataclass(frozen=True)
class Choice:
    name: str
    color: str
    description: str


STATUSES = [
    Choice("Todo", "GREEN", "This item hasn't been started"),
    Choice("In Progress", "YELLOW", "This is actively being worked on"),
    Choice("In Review", "BLUE", "Its PR is reviewed and waits for its merge"),
    Choice("Done", "PURPLE", "This has been completed"),
]
PRIORITIES = [
    Choice("P0", "RED", "Urgent: other work stops for it"),
    Choice("P1", "YELLOW", "Next"),
    Choice("P2", "GRAY", "Later"),
]
# Sizes, by the lines and topics a change will touch.
SIZES = [
    Choice("XS", "GREEN", "A few lines, one topic"),
    Choice("S", "GREEN", "Under about 100 lines"),
    Choice("M", "YELLOW", "Under about 300 lines"),
    Choice("L", "ORANGE", "About 500 lines, or several topics"),
    Choice("XL", "RED", "More than about 500 lines, or many topics"),
]
STATUS = "Status"
SELECTS = {STATUS: STATUSES, "Priority": PRIORITIES, "Size": SIZES}  # Status comes with every project


@dataclass(frozen=True)
class View:
    name: str
    layout: str  # TABLE_LAYOUT or BOARD_LAYOUT
    filter: str
    fields: tuple[str, ...]  # the visible fields, in order
    group_by: str | None = None  # set in the web UI: the API cannot


VIEWS = [
    View(
        "Build order",
        "TABLE_LAYOUT",
        "is:open -label:phase has:parent-issue",
        ("Title", "Status", "Parent issue", "Linked pull requests"),
        group_by="Parent issue",
    ),
    View("Phases", "TABLE_LAYOUT", "label:phase", ("Title", "Status", "Sub-issues progress")),
    View("Board", "BOARD_LAYOUT", "is:open -label:phase", ("Title", "Parent issue", "Labels")),
    View("Not planned", "TABLE_LAYOUT", "is:open no:parent-issue -label:phase", ("Title", "Labels", "Created")),
    View("Chores", "TABLE_LAYOUT", "is:open label:chore", ("Title", "Status", "Linked pull requests", "Created")),
]


class ErrorCode(StrEnum):
    USAGE = "usage"
    NO_STATUS_FIELD = "no_status_field"
    UNKNOWN_FIELD = "unknown_field"
    TOO_MANY_SUB_ISSUES = "too_many_sub_issues"
    COMMAND_FAILED = "command_failed"
    INTERRUPTED = "interrupted"
    INTERNAL = "internal"


USAGE = "caliper project sync [--dry-run]"


class RefusalError(Exception):
    def __init__(self, code: ErrorCode, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


@dataclass(frozen=True)
class Option:
    id: str
    name: str
    color: str
    description: str


@dataclass(frozen=True)
class LiveView:
    id: str
    name: str
    layout: str
    filter: str
    fields: tuple[str, ...]
    group_by: tuple[str, ...]


@dataclass(frozen=True)
class Item:
    id: str
    number: int | None  # None for what is not an issue of this repo
    open: bool


@dataclass
class Board:
    id: str
    fields: dict[str, str]  # name to id
    selects: dict[str, list[Option]]  # each single-select field by name, with its options
    views: list[LiveView]
    items: list[Item]  # in the project's order


@dataclass(frozen=True)
class Node:
    """An issue with its sub-issues, in their order."""

    number: int
    subs: tuple["Node", ...] = ()


@dataclass(frozen=True)
class PhaseIssue:
    number: int
    title: str
    association: str
    subs: tuple[Node, ...] = field(default_factory=tuple)


PROJECT_QUERY = """
query($owner: String!, $number: Int!) {
  repositoryOwner(login: $owner) {
    ... on ProjectV2Owner {
      projectV2(number: $number) {
        id
        fields(first: 100) {
          nodes {
            ... on ProjectV2FieldCommon { id name }
            ... on ProjectV2SingleSelectField { options { id name color description } }
          }
        }
        views(first: 100) {
          nodes {
            id name layout filter
            fields(first: 100) { nodes { ... on ProjectV2FieldCommon { name } } }
            groupByFields(first: 10) { nodes { ... on ProjectV2FieldCommon { name } } }
          }
        }
      }
    }
  }
}
"""

CREATE_FIELD = """
mutation($project: ID!, $name: String!, $options: [ProjectV2SingleSelectFieldOptionInput!]!) {
  createProjectV2Field(input: {projectId: $project, dataType: SINGLE_SELECT, name: $name,
                               singleSelectOptions: $options}) { clientMutationId }
}
"""

ITEMS_QUERY = """
query($owner: String!, $number: Int!, $endCursor: String) {
  repositoryOwner(login: $owner) {
    ... on ProjectV2Owner {
      projectV2(number: $number) {
        items(first: 100, after: $endCursor) {
          nodes { id content { ... on Issue { number state repository { nameWithOwner } } } }
          pageInfo { hasNextPage endCursor }
        }
      }
    }
  }
}
"""

SUBS = "subIssues(first: 100) { totalCount nodes { number repository { nameWithOwner } subIssuesSummary { total } } }"

PHASES_QUERY = f"""
query($owner: String!, $name: String!, $endCursor: String) {{
  repository(owner: $owner, name: $name) {{
    issues(labels: ["{PHASE_LABEL}"], first: 100, after: $endCursor) {{
      nodes {{ number title authorAssociation {SUBS} }}
      pageInfo {{ hasNextPage endCursor }}
    }}
  }}
}}
"""

SUB_ISSUES_QUERY = f"""
query($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{ issue(number: $number) {{ {SUBS} }} }}
}}
"""

CREATE_VIEW = """
mutation($project: ID!, $name: String!, $layout: ProjectV2ViewLayout!, $fields: [ID!]!) {
  createProjectV2View(input: {projectId: $project, name: $name, layout: $layout,
                              configuration: {visibleFieldIds: $fields}}) { projectV2View { id } }
}
"""

UPDATE_VIEW = """
mutation($view: ID!, $layout: ProjectV2ViewLayout!, $filter: String!, $fields: [ID!]!) {
  updateProjectV2View(input: {viewId: $view, layout: $layout, filter: $filter,
                              configuration: {visibleFieldIds: $fields}}) { projectV2View { id } }
}
"""

UPDATE_OPTIONS = """
mutation($field: ID!, $options: [ProjectV2SingleSelectFieldOptionInput!]!) {
  updateProjectV2Field(input: {fieldId: $field, singleSelectOptions: $options}) { clientMutationId }
}
"""

MOVE = """
mutation($project: ID!, $item: ID!, $after: ID) {
  updateProjectV2ItemPosition(input: {projectId: $project, itemId: $item, afterId: $after}) { clientMutationId }
}
"""


class GitHub:
    def __init__(self, repo_dir: Path, repo: settings.RepoSettings) -> None:
        self.repo_dir = repo_dir
        self.owner = repo.owner
        self.project = repo.project
        self._name: str | None = None

    def _graphql(self, query: str, variables: dict[str, Any]) -> Any:
        body = json.dumps({"query": query, "variables": variables})
        argv = ["gh", "api", "graphql", "--input", "-"]
        proc = subprocess.run(argv, cwd=self.repo_dir, input=body, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise issue.CommandFailedError(argv, proc.stderr or proc.stdout)
        return json.loads(proc.stdout)["data"]

    def _pages(self, query: str, jq: str, **fields: str) -> list[Any]:
        args = [f for k, v in fields.items() for f in ("-F", f"{k}={v}")]
        out = issue.run(
            ["gh", "api", "graphql", "--paginate", *args, "-f", f"query={query}", "--jq", jq], self.repo_dir
        )
        return [json.loads(line) for line in out.splitlines() if line]

    def repo_name(self) -> str:
        if self._name is None:
            self._name = issue.run(
                ["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], self.repo_dir
            ).strip()
        return self._name

    def board(self) -> Board:
        owner = self._graphql(PROJECT_QUERY, {"owner": self.owner, "number": self.project})["repositoryOwner"]
        if owner is None:
            raise issue.unknown_owner(self.owner)
        p = owner["projectV2"]
        fields = [f for f in p["fields"]["nodes"] if f]
        views = [
            LiveView(
                v["id"], v["name"], v["layout"], v["filter"] or "",
                tuple(f["name"] for f in v["fields"]["nodes"] if f),
                tuple(f["name"] for f in v["groupByFields"]["nodes"] if f),
            )
            for v in p["views"]["nodes"]
        ]  # fmt: skip
        nodes = self._pages(
            ITEMS_QUERY, ".data.repositoryOwner.projectV2.items.nodes[]", owner=self.owner, number=str(self.project)
        )
        name = self.repo_name()
        items = []
        for n in nodes:
            c = n["content"] or {}
            ours = c.get("repository", {}).get("nameWithOwner") == name
            items.append(Item(n["id"], c["number"] if ours else None, c.get("state") == "OPEN"))
        return Board(
            p["id"],
            {f["name"]: f["id"] for f in fields},
            {
                f["name"]: [Option(o["id"], o["name"], o["color"], o["description"]) for o in f["options"]]
                for f in fields
                if "options" in f
            },
            views,
            items,
        )

    def _children(self, number: int, subs: dict[str, Any]) -> tuple[Node, ...]:
        if subs["totalCount"] > len(subs["nodes"]):
            raise RefusalError(
                ErrorCode.TOO_MANY_SUB_ISSUES,
                f"issue #{number} has {subs['totalCount']} sub-issues, more than one page ({len(subs['nodes'])})",
            )
        # A sub-issue of another repo is not this repo's issue of the same number: it is left out.
        return tuple(
            Node(s["number"], self.sub_issues(s["number"]) if s["subIssuesSummary"]["total"] else ())
            for s in subs["nodes"]
            if s["repository"]["nameWithOwner"] == self.repo_name()
        )

    def sub_issues(self, number: int) -> tuple[Node, ...]:
        owner, name = self.repo_name().split("/")
        data = self._graphql(SUB_ISSUES_QUERY, {"owner": owner, "name": name, "number": number})
        return self._children(number, data["repository"]["issue"]["subIssues"])

    def phases(self) -> list[PhaseIssue]:
        """Every issue labelled phase, open or closed, whoever filed it, with its tree of sub-issues."""
        nodes = self._pages(PHASES_QUERY, ".data.repository.issues.nodes[]", owner="{owner}", name="{repo}")
        return [
            PhaseIssue(p["number"], p["title"], p["authorAssociation"], self._children(p["number"], p["subIssues"]))
            for p in nodes
        ]

    def create_view(self, project: str, view: View, field_ids: list[str]) -> str:
        data = self._graphql(
            CREATE_VIEW, {"project": project, "name": view.name, "layout": view.layout, "fields": field_ids}
        )
        return data["createProjectV2View"]["projectV2View"]["id"]

    def update_view(self, view_id: str, view: View, field_ids: list[str]) -> None:
        self._graphql(UPDATE_VIEW, {"view": view_id, "layout": view.layout, "filter": view.filter, "fields": field_ids})

    def set_options(self, field_id: str, options: list[dict[str, str]]) -> None:
        self._graphql(UPDATE_OPTIONS, {"field": field_id, "options": options})

    def create_select(self, project: str, name: str, options: list[dict[str, str]]) -> None:
        self._graphql(CREATE_FIELD, {"project": project, "name": name, "options": options})

    def move(self, project: str, item: str, after: str | None) -> None:
        self._graphql(MOVE, {"project": project, "item": item, "after": after})


def walk(nodes: tuple[Node, ...]) -> list[int]:
    return [n for node in nodes for n in [node.number, *walk(node.subs)]]


def build_order(phases: list[PhaseIssue], items: list[Item]) -> list[str]:
    """The item ids in build order (I3)."""

    def rank(p: PhaseIssue) -> tuple[int, int]:
        m = PHASE_TITLE.match(p.title)
        return (int(m.group(1)) if m else sys.maxsize, p.number)

    by_number = {i.number: i for i in items if i.number is not None}
    planned: list[int] = []
    for p in sorted((p for p in phases if p.association in WRITERS), key=rank):
        planned += [n for n in [p.number, *walk(p.subs)] if n not in planned]
    placed = [by_number[n] for n in planned if n in by_number]
    rest = sorted((i for i in by_number.values() if i.number not in set(planned)), key=lambda i: i.number or 0)
    others = [i for i in items if i.number is None]
    return [i.id for i in [*placed, *(i for i in rest if i.open), *(i for i in rest if not i.open), *others]]


def unplanned_missing(phases: list[PhaseIssue], items: list[Item]) -> list[int]:
    on = {i.number for i in items}
    return [n for p in phases if p.association in WRITERS for n in [p.number, *walk(p.subs)] if n not in on]


def kept(current: list[str], target: list[str]) -> set[str]:
    """The longest run of items already in target order: these stay, the others move."""
    index = {item: k for k, item in enumerate(target)}
    seq = [index[i] for i in current]
    tails: list[int] = []  # tails[k]: the position in seq ending the best increasing run of length k + 1
    prev = [-1] * len(seq)
    for pos, value in enumerate(seq):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if seq[tails[mid]] < value:
                lo = mid + 1
            else:
                hi = mid
        prev[pos] = tails[lo - 1] if lo else -1
        if lo == len(tails):
            tails.append(pos)
        else:
            tails[lo] = pos
    stay: set[str] = set()
    pos = tails[-1] if tails else -1
    while pos != -1:
        stay.add(current[pos])
        pos = prev[pos]
    return stay


def moves(current: list[str], target: list[str]) -> list[tuple[str, str | None]]:
    """Each move as (item, the item it goes after, or None for the top), in the order to make them."""
    stay = kept(current, target)
    return [(item, target[k - 1] if k else None) for k, item in enumerate(target) if item not in stay]


def select_options(spec: list[Choice], live: list[Option]) -> list[dict[str, str]] | None:
    """The options to set, the live ones kept as they are; None when all are there, in order."""
    have = {o.name: o for o in live}
    names = {s.name for s in spec}
    if [o.name for o in live if o.name in names] == [s.name for s in spec]:
        return None
    wanted = [
        {"id": have[s.name].id, "name": s.name, "color": have[s.name].color, "description": have[s.name].description}
        if s.name in have
        else {"name": s.name, "color": s.color, "description": s.description}
        for s in spec
    ]
    extra = [
        {"id": o.id, "name": o.name, "color": o.color, "description": o.description}
        for o in live
        if o.name not in names
    ]
    return wanted + extra


def field_ids(board: Board, view: View) -> list[str]:
    missing = [f for f in view.fields if f not in board.fields]
    if missing:
        raise RefusalError(
            ErrorCode.UNKNOWN_FIELD,
            f"view {view.name!r} shows fields the project does not have: {', '.join(missing)}",
            hint="add the field to the project, or remove it from VIEWS in caliper.issues.project",
        )
    return [board.fields[f] for f in view.fields]


def sync(gh: GitHub, *, dry_run: bool, just_added: dict[int, str] | None = None) -> dict[str, Any]:
    """`just_added` are the items of open issues just put on the project, by issue number: GitHub lists a new item a
    little late, so one it leaves out is placed by its id."""
    board = gh.board()
    if STATUS not in board.selects:
        raise RefusalError(
            ErrorCode.NO_STATUS_FIELD,
            f"project {gh.project} has no Status field",
            hint="a new project has one; check repo.project in .caliper.toml",
        )
    result: dict[str, Any] = {"dry_run": dry_run}
    ids_of = {view.name: field_ids(board, view) for view in VIEWS}  # every view is checked before anything is written

    created_fields, added, reordered = [], {}, []
    for name, spec in SELECTS.items():
        if name not in board.selects:
            if not dry_run:
                gh.create_select(
                    board.id, name, [{"name": c.name, "color": c.color, "description": c.description} for c in spec]
                )
            created_fields.append(name)
            continue
        live_names = {o.name for o in board.selects[name]}
        if new := [c.name for c in spec if c.name not in live_names]:
            added[name] = new
        if (options := select_options(spec, board.selects[name])) is not None:
            if not new:
                reordered.append(name)
            if not dry_run:
                gh.set_options(board.fields[name], options)
    result["fields_created"] = created_fields
    result["options_added"] = added
    result["options_reordered"] = reordered

    live = {v.name: v for v in board.views}
    created, updated, manual = [], [], []
    for view in VIEWS:
        ids = ids_of[view.name]
        have = live.get(view.name)
        if have is None:
            if not dry_run:
                gh.update_view(gh.create_view(board.id, view, ids), view, ids)
            created.append(view.name)
        # The API reports the visible fields in an order of its own, so they are compared as a set.
        elif (have.layout, have.filter, set(have.fields)) != (view.layout, view.filter, set(view.fields)):
            if not dry_run:
                gh.update_view(have.id, view, ids)
            updated.append(view.name)
        if view.group_by and (have is None or view.group_by not in have.group_by):
            manual.append(f"group the view {view.name!r} by {view.group_by!r}: open it, View options > Group by")
    result["views_created"] = created
    result["views_updated"] = updated
    result["other_views"] = [v.name for v in board.views if v.name not in {w.name for w in VIEWS}]

    phases = gh.phases()
    current = [i.id for i in board.items]
    listed = {i.number for i in board.items}
    items = [*board.items, *(Item(i, n, True) for n, i in (just_added or {}).items() if n not in listed)]
    planned = moves(current, build_order(phases, items))  # an item not in current always moves
    if not dry_run:
        for item, after in planned:
            gh.move(board.id, item, after)
    result["items"] = len(items)
    result["moved"] = len(planned)
    missing = unplanned_missing(phases, items)
    result["not_on_project"] = missing
    if missing:
        add = f"gh project item-add {gh.project} --owner {gh.owner} --url <issue url>"
        manual.append(f"add each to the project, then rerun: {add}")
    result["manual"] = manual
    return result


def dispatch(argv: list[str], cwd: Path, gh: GitHub | None, added: dict[int, str] | None) -> dict[str, Any]:
    match argv:
        case ["sync", *rest] if rest in ([], ["--dry-run"]):
            # The settings are read once the arguments are checked.
            return sync(gh or GitHub(cwd, settings.load(cwd).repo), dry_run=bool(rest), just_added=added)
        case _:
            raise RefusalError(ErrorCode.USAGE, f"usage: {USAGE}")


def execute(
    argv: list[str], cwd: Path, gh: GitHub | None = None, added: dict[int, str] | None = None
) -> dict[str, Any]:
    try:
        return {"ok": True, **dispatch(argv, cwd, gh, added)}
    except RefusalError as e:
        envelope: dict[str, Any] = {"ok": False, "error": e.code, "message": e.message}
        if e.hint:
            envelope["hint"] = e.hint
        return envelope
    except settings.SettingsError as e:
        return e.envelope()
    except issue.CommandFailedError as e:
        return issue.rate_limited(e, cwd) or {"ok": False, "error": ErrorCode.COMMAND_FAILED, "message": str(e)}
    except KeyboardInterrupt:
        return {"ok": False, "error": ErrorCode.INTERRUPTED, "message": "interrupted"}
    except Exception as e:  # the caller gets an envelope, never a traceback
        return {"ok": False, "error": ErrorCode.INTERNAL, "message": f"{type(e).__name__}: {e}"}
