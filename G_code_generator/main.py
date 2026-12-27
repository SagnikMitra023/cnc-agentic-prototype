from typing import Optional, Literal, TypedDict
import queue
import re
import threading
import tkinter as tk
from tkinter import ttk

import matplotlib
matplotlib.use("TkAgg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

from langchain_ollama import ChatOllama
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel, Field


# ============================================================
# 1. MACHINE CONFIGURATION
# ============================================================

XMIN, XMAX = 0, 100
YMIN, YMAX = 0, 100
ZMIN, ZMAX = 0, 100

SPINDLE_SPEED_MIN = 1000
SPINDLE_SPEED_MAX = 10000
DEFAULT_SPINDLE_SPEED = 1000

FEED_RATE_MIN = 10.0
FEED_RATE_MAX = 500.0

GCODE_PROGRAM_HEADER = "G21\nG90"

MAX_CLARIFICATION_ATTEMPTS = 8


# ============================================================
# 2. MACHINE STATE
# ============================================================

class MachineState(TypedDict):
    user_command: str
    conversation: list[dict]
    attempts: int
    max_attempts: int
    aborted: bool

    needs_fix: bool
    fix_reason: str

    # snapshot of the last extraction — used to merge across turns
    prior_extraction: dict

    actions: list[str]
    x: Optional[float]
    y: Optional[float]
    z: Optional[float]
    spindle_speed: Optional[float]
    feed_rate: Optional[float]
    spindle_direction: Optional[str]

    valid: bool
    validation_message: str

    approved: bool
    machine_x: float
    machine_y: float
    machine_z: float
    machine_spindle_speed: float
    machine_feed_rate: float
    spindle_on: bool
    machine_spindle_direction: Optional[str]
    gcode: str
    result: str


# ============================================================
# 3. STRUCTURED LLM OUTPUT
# ============================================================

class MachineCommand(BaseModel):
    actions: list[Literal["MOVE", "FEED_MOVE", "SPINDLE_ON", "SPINDLE_OFF"]] = Field(
        default_factory=list,
        description="Every requested CNC action, in the order requested.",
    )
    x: Optional[float] = Field(default=None, description="Explicit X coordinate.")
    y: Optional[float] = Field(default=None, description="Explicit Y coordinate.")
    z: Optional[float] = Field(default=None, description="Explicit Z coordinate.")
    spindle_speed: Optional[float] = Field(default=None, description="Explicit spindle speed in RPM.")
    feed_rate: Optional[float] = Field(default=None, description="Explicit feed rate in mm/min.")
    spindle_direction: Optional[Literal["CW", "CCW"]] = Field(
        default=None, description="Explicit spindle direction. Null if not specified.",
    )


# ============================================================
# 4. UI BRIDGE
# ============================================================

UI_BRIDGE: "UIEventBridge | None" = None


class UIEventBridge:
    def __init__(self, root: tk.Tk, event_queue: "queue.Queue"):
        self.root = root
        self.q = event_queue
        self.approval_event = threading.Event()
        self.approval_result: Optional[bool] = None
        self.clarification_event = threading.Event()
        self.clarification_result: Optional[str] = None
        self.abort_event = threading.Event()
        self._last_wait_aborted = False
        self.gcode_header_emitted = False

    def emit(self, event_type: str, payload=None) -> None:
        self.q.put((event_type, payload))

    def wait_for_approval(self, timeout: float = 600.0) -> bool:
        self._last_wait_aborted = False
        if self.abort_event.is_set():
            self.abort_event.clear()
            self._last_wait_aborted = True
            return False
        self.approval_event.clear()
        self.approval_result = None
        self.emit("needs_approval", None)
        got = self.approval_event.wait(timeout=timeout)
        if self.abort_event.is_set():
            self.abort_event.clear()
            self._last_wait_aborted = True
            return False
        if not got:
            self.emit("log", "Approval timed out; command cancelled.")
            return False
        return bool(self.approval_result)

    def submit_approval(self, approved: bool) -> None:
        self.approval_result = approved
        self.approval_event.set()

    def wait_for_clarification(self, prompt: str, timeout: float = 600.0) -> Optional[str]:
        self._last_wait_aborted = False
        if self.abort_event.is_set():
            self.abort_event.clear()
            self._last_wait_aborted = True
            return None
        self.clarification_event.clear()
        self.clarification_result = None
        self.emit("needs_clarification", prompt)
        got = self.clarification_event.wait(timeout=timeout)
        if self.abort_event.is_set():
            self.abort_event.clear()
            self._last_wait_aborted = True
            return None
        if not got:
            self.emit("log", "Clarification timed out.")
            return None
        return self.clarification_result

    def submit_clarification(self, text: str) -> None:
        self.clarification_result = text
        self.clarification_event.set()

    def submit_abort(self) -> None:
        self.abort_event.set()
        self.clarification_event.set()
        self.approval_event.set()

    def was_aborted(self) -> bool:
        return self._last_wait_aborted

    def preview_with_header(self, gcode: str) -> str:
        if not gcode:
            return gcode
        if not self.gcode_header_emitted:
            return GCODE_PROGRAM_HEADER + "\n" + gcode
        return gcode


def log(msg: str) -> None:
    if UI_BRIDGE is not None:
        UI_BRIDGE.emit("log", msg)
    else:
        print(msg)


# ============================================================
# 5. LOCAL LLM
# ============================================================

llm = ChatOllama(
    model="qwen2.5:3b",
    base_url="http://127.0.0.1:11434",
    temperature=0,
    timeout=60,
)

llm = llm.with_structured_output(MachineCommand)


# ============================================================
# 6. UNIFIED PARSER PROMPT + INTERPRET NODES
# ============================================================

_PARSER_RULES = """
You are a structured command parser for a VIRTUAL CNC training simulator.

Your ONLY task is to extract (first turn) or update (clarification turn)
the operator's requested actions and explicitly stated values into the
required structured output schema.

Do not generate G-code.
Do not execute commands.
Do not validate machine limits.
Do not approve or reject commands.
Do not invent missing values.

============================================================
INPUTS
============================================================

You will receive two inputs:

  PENDING STATE
    The current parsed state, or the literal string
    "(none - first turn)" if this is the operator's first message
    for the current command.

  OPERATOR MESSAGE
    The newest message from the operator. On the first turn this is
    a fresh command. On a clarification turn this is the operator's
    reply to a clarification question (e.g. "F200", "make it rapid",
    "1500 rpm clockwise", "actually skip the spindle").

Determine the turn type from PENDING STATE:

  - PENDING STATE == "(none - first turn)"
      FIRST TURN: extract everything from OPERATOR MESSAGE. All
      fields not explicitly stated MUST be null. Do not invent.

  - PENDING STATE contains actions / values
      CLARIFICATION TURN: merge OPERATOR MESSAGE into the pending
      state using the MERGE RULES below. Return the COMPLETE merged
      state.

============================================================
SUPPORTED ACTIONS
============================================================

1. MOVE
   Rapid tool movement (G00) to a specified position.

2. FEED_MOVE
   Cutting/feed move (G01) to a specified position with a feed rate.

3. SPINDLE_ON
   Start the spindle.

4. SPINDLE_OFF
   Stop the spindle.

============================================================
ACTION KEYWORD MAP
============================================================

MOVE (rapid, G00):
  "move", "go to", "position at", "rapid", "travel to",
  "jog to", "go home"
  (no feed rate keyword nearby)

FEED_MOVE (cutting, G01):
  "cut", "mill", "machine", "feed", "advance",
  "slowly move", "cut to", "machine to", "feed to"
  OR any explicit feed rate word: "F", "feed rate",
  "feedrate", "mm/min", "mm per minute"

If BOTH a move keyword and a feed rate are present, choose FEED_MOVE.
If the operator says "cut" but provides no feed rate, still choose
FEED_MOVE. Python validation will reject it for a missing feed rate;
that is the correct behaviour.

============================================================
STRICT RULE: AT MOST ONE MOVEMENT ACTION PER COMMAND
============================================================

The final merged state may contain at most ONE movement action
(MOVE or FEED_MOVE). It may combine that single movement with
spindle actions in any order.

Invalid (NEVER emit these):
- ["MOVE", "FEED_MOVE"]
- ["FEED_MOVE", "MOVE"]
- ["MOVE", "MOVE"]
- ["FEED_MOVE", "FEED_MOVE"]

If the operator requests two movements (in either the first turn
or a clarification), keep ONLY the LAST one along with any spindle
actions.

============================================================
CRITICAL RULE: EXTRACT ONLY WHAT IS STATED
============================================================

Extract ONLY values that are LITERALLY present in the text.
Do NOT invent. Do NOT substitute defaults. Do NOT "help".
Return null for any value the operator did not explicitly state.
The word "null" is a valid and expected answer.

============================================================
COORDINATE EXTRACTION
============================================================

Extract X, Y, Z when explicitly provided. Formats:
  X=10, Y=20, Z=30
  X10 Y20 Z30
  move to x 10, y 20, z 30

Rules:
1. Return coordinates as numbers, not strings.
2. If a coordinate is not explicitly stated, return null for it.

============================================================
SPINDLE SPEED EXTRACTION
============================================================

The field spindle_speed is the explicitly stated speed in RPM.

Recognize: "1500 rpm", "1500 RPM", "1500 rev/min", "1.5k rpm",
"spindle speed 1500", "run at 1500".

Rules:
1. Return only the number (1500, not "1500 rpm").
2. "1.5k rpm" means 1500.
3. If no speed is stated, return null.

============================================================
FEED RATE EXTRACTION
============================================================

The field feed_rate is the explicitly stated cutting feed in mm/min.

Recognize: "F=200", "F200", "feed 200", "feed rate 200",
"200 mm/min", "200 mm per minute".

Rules:
1. Return only the number (200, not "200 mm/min").
2. If no feed rate is stated, return null.

============================================================
SPINDLE DIRECTION EXTRACTION
============================================================

Clockwise -> "CW". Counterclockwise / anticlockwise -> "CCW".
If direction is not stated, return null. Do NOT infer.

============================================================
ACTION ORDER
============================================================

Preserve the order in which actions appear in the input.
On a clarification turn, preserve the order of pending actions
unless the clarification explicitly reorders them.

============================================================
MERGE RULES (clarification turns only)
============================================================

When PENDING STATE is populated, apply these rules in order:

1. FIELDS (x, y, z, spindle_speed, feed_rate, spindle_direction)
   - If OPERATOR MESSAGE supplies a value for a field, use the new
     value.
   - If OPERATOR MESSAGE is silent about a field, KEEP the pending
     value.
   - Do NOT invent a value that is neither in the pending state nor
     in the operator message.

2. ACTIONS
   - REPLACE: if the clarification changes the movement type
     ("make it rapid", "use G01 instead", "actually cut instead of
     move"), replace the pending MOVE/FEED_MOVE with the new one.
   - REMOVE: if the clarification cancels an action ("no spindle",
     "skip the move", "drop the feed", "actually don't move"),
     remove that action from the merged list.
   - ADD: if the clarification introduces a new action ("also start
     the spindle", "stop the spindle too"), append it in the order
     mentioned.
   - KEEP: if the clarification is silent about an action, keep it.
   - PRESERVE ORDER of pending actions unless the clarification
     explicitly reorders them.
   - If the clarification resolves a pending command to empty
     (e.g. "cancel it"), return actions = [].

3. AMBIGUOUS OR EMPTY
   - If the clarification supplies no actionable signal (e.g.
     "yes", "ok", "sure"), return the pending state unchanged.
   - Never wipe a pending action because the clarification is
     short. Only remove an action when the operator explicitly
     cancels it.

============================================================
EXAMPLES — FIRST TURN
============================================================

Example 1
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Start the spindle clockwise at 1500 rpm
Output:
actions = ["SPINDLE_ON"]
x = null, y = null, z = null
spindle_speed = 1500
feed_rate = null
spindle_direction = "CW"

Example 2
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Move to X=10, Y=20, Z=30
Output:
actions = ["MOVE"]
x = 10, y = 20, z = 30
spindle_speed = null
feed_rate = null
spindle_direction = null

Example 3
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Cut to X=10 Y=20 Z=5 at a feed rate of 200 mm/min
Output:
actions = ["FEED_MOVE"]
x = 10, y = 20, z = 5
spindle_speed = null
feed_rate = 200
spindle_direction = null

Example 4
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Start the spindle clockwise at 1500 rpm and cut to X=10 Y=20 Z=5 at F=200
Output:
actions = ["SPINDLE_ON", "FEED_MOVE"]
x = 10, y = 20, z = 5
spindle_speed = 1500
feed_rate = 200
spindle_direction = "CW"

Example 5
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Stop the spindle
Output:
actions = ["SPINDLE_OFF"]
x = null, y = null, z = null
spindle_speed = null
feed_rate = null
spindle_direction = null

Example 6
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Tell me a joke
Output:
actions = []
x = null, y = null, z = null
spindle_speed = null
feed_rate = null
spindle_direction = null

Example 7 — MISSING FEED RATE
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Cut to X=10 Y=20 Z=30
Output:
actions = ["FEED_MOVE"]
x = 10, y = 20, z = 30
spindle_speed = null
feed_rate = null            <-- do not invent a feed rate
spindle_direction = null

Example 8 — MISSING SPINDLE PARAMS
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Start the spindle
Output:
actions = ["SPINDLE_ON"]
x = null, y = null, z = null
spindle_speed = null
feed_rate = null
spindle_direction = null

Example 9 — MISSING Z
PENDING STATE: (none - first turn)
OPERATOR MESSAGE:
Move to X10 Y20
Output:
actions = ["MOVE"]
x = 10, y = 20, z = null    <-- do not invent a Z
spindle_speed = null
feed_rate = null
spindle_direction = null

============================================================
EXAMPLES — CLARIFICATION TURN
============================================================

Example 10 — SUPPLY MISSING FEED RATE
PENDING STATE:
  actions=[FEED_MOVE], x=10, y=10, z=5, feed_rate=null,
  spindle_speed=null, spindle_direction=null
OPERATOR MESSAGE:
F200
Output:
actions = ["FEED_MOVE"]
x = 10, y = 10, z = 5
spindle_speed = null
feed_rate = 200
spindle_direction = null

Example 11 — CHANGE MOVEMENT TYPE
PENDING STATE:
  actions=[FEED_MOVE], x=10, y=10, z=5, feed_rate=200
OPERATOR MESSAGE:
make it rapid
Output:
actions = ["MOVE"]              <-- FEED_MOVE replaced with MOVE
x = 10, y = 10, z = 5
spindle_speed = null
feed_rate = 200                 <-- silent, kept from pending
spindle_direction = null

Example 12 — FILL SPINDLE PARAMS
PENDING STATE:
  actions=[SPINDLE_ON, FEED_MOVE], x=5, y=5, z=5,
  feed_rate=100, spindle_speed=null, spindle_direction=null
OPERATOR MESSAGE:
1500 rpm clockwise
Output:
actions = ["SPINDLE_ON", "FEED_MOVE"]
x = 5, y = 5, z = 5
spindle_speed = 1500
feed_rate = 100
spindle_direction = "CW"

Example 13 — CANCEL AN ACTION
PENDING STATE:
  actions=[SPINDLE_ON, FEED_MOVE], x=5, y=5, z=5,
  feed_rate=100, spindle_speed=1500, spindle_direction="CW"
OPERATOR MESSAGE:
actually skip the spindle
Output:
actions = ["FEED_MOVE"]         <-- SPINDLE_ON dropped
x = 5, y = 5, z = 5
spindle_speed = 1500
feed_rate = 100
spindle_direction = "CW"

Example 14 — CORRECT A COORDINATE
PENDING STATE:
  actions=[MOVE], x=10, y=20, z=5
OPERATOR MESSAGE:
Z is 15
Output:
actions = ["MOVE"]
x = 10, y = 20, z = 15
spindle_speed = null
feed_rate = null
spindle_direction = null

Example 15 — SILENT CLARIFICATION
PENDING STATE:
  actions=[MOVE], x=10, y=20, z=5
OPERATOR MESSAGE:
ok
Output:
actions = ["MOVE"]              <-- unchanged
x = 10, y = 20, z = 5
spindle_speed = null
feed_rate = null
spindle_direction = null

Example 16 — CANCELLATION
PENDING STATE:
  actions=[SPINDLE_ON, FEED_MOVE], x=5, y=5, z=5,
  feed_rate=100, spindle_speed=1500, spindle_direction="CW"
OPERATOR MESSAGE:
cancel it
Output:
actions = []
x = null, y = null, z = null
spindle_speed = null
feed_rate = null
spindle_direction = null

============================================================
STRICTNESS RULE
============================================================

If a value is not literally present in the operator message AND
not present in the pending state, return null. Returning a value
not stated by the operator is a critical error.

============================================================
FINAL INSTRUCTIONS
============================================================

Parse the inputs below using the rules and examples.

Return only the fields defined by the structured output schema:
- actions
- x
- y
- z
- spindle_speed
- feed_rate
- spindle_direction

All numeric fields must be numeric values or null.
Do not return explanatory text.
Do not substitute defaults for missing values.
"""


def _latest_user_text(state: MachineState) -> str:
    for m in reversed(state.get("conversation", [])):
        if m["role"] == "user":
            return m["content"]
    return state.get("user_command", "")


def _fmt(v):
    return "null" if v is None else str(v)


def _format_prior_block(prior: dict) -> str:
    """Format the pending state for the LLM prompt."""
    if not prior:
        return "(none - first turn)"
    return (
        f"actions={prior.get('actions', [])}, "
        f"x={_fmt(prior.get('x'))}, y={_fmt(prior.get('y'))}, z={_fmt(prior.get('z'))}, "
        f"spindle_speed={_fmt(prior.get('spindle_speed'))}, "
        f"feed_rate={_fmt(prior.get('feed_rate'))}, "
        f"spindle_direction={_fmt(prior.get('spindle_direction'))}"
    )


def _format_pending_summary(prior: dict) -> str:
    """Human-readable summary shown to the operator during clarification."""
    if not prior:
        return ""
    parts = []

    actions = prior.get("actions") or []
    if actions:
        parts.append("actions=" + "->".join(actions))

    for field, label, unit in (
        ("x", "X", ""),
        ("y", "Y", ""),
        ("z", "Z", ""),
        ("spindle_speed", "spindle speed", " RPM"),
        ("spindle_direction", "spindle direction", ""),
        ("feed_rate", "feed rate", " mm/min"),
    ):
        v = prior.get(field)
        if v is not None:
            parts.append(f"{label}={v}{unit}")

    return ", ".join(parts)


def _build_prompt(pending_state: str, command: str) -> str:
    return (
        f"{_PARSER_RULES}\n\n"
        f"============================================================\n"
        f"INPUTS TO PARSE\n"
        f"============================================================\n\n"
        f"PENDING STATE:\n{pending_state}\n\n"
        f"OPERATOR MESSAGE:\n{command}\n"
    )


def _merge_extraction(latest: str, response: MachineCommand, prior: dict) -> dict:
    """Merge the LLM's structured output with regex-ground-truthed values.

    Priority per field:  regex from the latest message  >  LLM output  >  prior.
    Actions: LLM output is trusted (it handles cancellations / rephrasing),
    with a fallback to prior actions if the LLM returned an empty list while
    a pending command exists (so a silent clarification cannot wipe a command).
    """
    merged: dict = {}

    extractors = {
        "x": lambda t: _extract_axis(t, "X"),
        "y": lambda t: _extract_axis(t, "Y"),
        "z": lambda t: _extract_axis(t, "Z"),
        "spindle_speed": _extract_speed,
        "feed_rate": _extract_feed,
    }
    for field, extractor in extractors.items():
        regex_vals = extractor(latest)
        if regex_vals:
            merged[field] = regex_vals[-1]
        elif getattr(response, field) is not None:
            merged[field] = getattr(response, field)
        else:
            merged[field] = prior.get(field)

    regex_dir = _extract_direction(latest)
    if regex_dir:
        merged["spindle_direction"] = regex_dir
    elif response.spindle_direction is not None:
        merged["spindle_direction"] = response.spindle_direction
    else:
        merged["spindle_direction"] = prior.get("spindle_direction")

    llm_actions = list(response.actions or [])
    if not llm_actions and (prior.get("actions") or []):
        llm_actions = list(prior["actions"])
    merged["actions"] = llm_actions

    return merged


def _run_parser(state: MachineState, tag: str) -> dict:
    """Shared body for both interpret nodes: build prompt, invoke, merge."""
    prior = state.get("prior_extraction") or {}
    latest = _latest_user_text(state)

    prompt = _build_prompt(_format_prior_block(prior), latest)

    try:
        response = llm.invoke(prompt)
        log(f"--- LLM {tag} (attempt {state.get('attempts', 0) + 1}) ---")
        log(f"Actions: {response.actions}")
        log(f"X: {response.x}  Y: {response.y}  Z: {response.z}")
        log(f"Spindle Speed: {response.spindle_speed}  Direction: {response.spindle_direction}")
        log(f"Feed Rate: {response.feed_rate}")

        merged = _merge_extraction(latest, response, prior)
        log(f"MERGED STATE: {merged}")

        return {
            **merged,
            "prior_extraction": merged,
            "needs_fix": False, "fix_reason": "",
            "validation_message": "", "valid": False,
            "gcode": "", "approved": False,
        }
    except Exception as e:
        log(f"LLM {tag} ERROR: {e}")
        return {
            "needs_fix": True,
            "fix_reason": (
                f"I had trouble parsing your message ({e}). "
                "Could you rephrase it? Example: 'Cut to X=10 Y=20 Z=5 at F=200'."
            ),
        }


def interpret_command(state: MachineState):
    """First-turn interpretation (PENDING STATE is empty)."""
    return _run_parser(state, "INTERPRETATION")


def interpret_clarification(state: MachineState):
    """Clarification-turn interpretation (PENDING STATE is populated)."""
    prior = state.get("prior_extraction") or {}
    if not prior:
        # No pending command to clarify against — treat as first turn.
        return interpret_command(state)
    return _run_parser(state, "CLARIFICATION INTERPRETATION")


# ============================================================
# 7. REGEX EXTRACTORS (ground truth from operator text)
# ============================================================

_NUMBER_PATTERN = r"-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?"


def _extract_axis(text: str, axis: str) -> list[float]:
    pattern = re.compile(
        rf"\b{axis}\s*(?:to|at|is|=|:)?\s*({_NUMBER_PATTERN})",
        re.IGNORECASE,
    )
    return [float(m.group(1)) for m in pattern.finditer(text)]


def _extract_feed(text: str) -> list[float]:
    patterns = [
        re.compile(rf"\bF\s*(?:to|at|=|:)?\s*({_NUMBER_PATTERN})", re.IGNORECASE),
        re.compile(
            rf"\bfeed(?:\s*rate)?\s*(?:to|at|=|:)?\s*({_NUMBER_PATTERN})",
            re.IGNORECASE,
        ),
        re.compile(
            rf"({_NUMBER_PATTERN})\s*(?:mm\s*/\s*min|mm\s+per\s+min)",
            re.IGNORECASE,
        ),
    ]
    out = []
    for p in patterns:
        out.extend(float(m.group(1)) for m in p.finditer(text))
    return out


def _extract_speed(text: str) -> list[float]:
    out = []
    for m in re.finditer(
        rf"({_NUMBER_PATTERN})\s*[kK]\s*(?:rpm|rev|r\.?p\.?m\.?)", text, re.IGNORECASE
    ):
        out.append(float(m.group(1)) * 1000.0)
    plain = [
        re.compile(
            rf"({_NUMBER_PATTERN})\s*(?:rpm|r\.?p\.?m\.?|rev\s*/\s*min|revolutions?\s+per\s+minute)",
            re.IGNORECASE,
        ),
        re.compile(rf"\bspindle\s+speed\s*(?:to|at|=|:)?\s*({_NUMBER_PATTERN})", re.IGNORECASE),
        re.compile(rf"\bS\s*(?:to|at|=|:)?\s*({_NUMBER_PATTERN})", re.IGNORECASE),
    ]
    for p in plain:
        out.extend(float(m.group(1)) for m in p.finditer(text))
    return out


def _extract_direction(text: str) -> Optional[str]:
    matches = []
    for m in re.finditer(
        r"\b(counter\s*-?\s*clockwise|anticlockwise|ccw|cw|clockwise)\b",
        text, re.IGNORECASE,
    ):
        tok = m.group(1).lower().replace(" ", "").replace("-", "")
        if tok in ("counterclockwise", "anticlockwise", "ccw"):
            matches.append("CCW")
        else:
            matches.append("CW")
    return matches[-1] if matches else None


# ============================================================
# 8. VALIDATION
# ============================================================

def validate_command(state: MachineState):
    if state.get("needs_fix"):
        return {}

    actions = state["actions"]
    x, y, z = state["x"], state["y"], state["z"]
    speed = state["spindle_speed"]
    feed_rate = state["feed_rate"]
    direction = state["spindle_direction"]

    def fix(message: str):
        return {"valid": False, "needs_fix": True, "fix_reason": message}

    if not actions:
        return fix(
            "I couldn't identify any supported action. I can: "
            "(a) rapid move - e.g. 'Move to X=10 Y=20 Z=30'; "
            "(b) cutting move - e.g. 'Cut to X=10 Y=20 Z=5 at F=200'; "
            "(c) start the spindle - e.g. 'Start spindle CW at 1500 rpm'; "
            "(d) stop the spindle - 'Stop the spindle'. What would you like to do?"
        )
    supported = {"MOVE", "FEED_MOVE", "SPINDLE_ON", "SPINDLE_OFF"}
    if any(a not in supported for a in actions):
        return fix("One of the requested actions is not supported.")
    if len(actions) != len(set(actions)):
        return fix("You asked for the same action twice. Please issue a single movement per command.")
    if "SPINDLE_ON" in actions and "SPINDLE_OFF" in actions:
        return fix("You asked to both start and stop the spindle - please split those commands.")
    move_like = [a for a in actions if a in {"MOVE", "FEED_MOVE"}]
    if len(move_like) > 1:
        return fix("Only one movement per command is allowed. Which single movement should I execute?")

    if move_like:
        missing = [n for n, v in (("X", x), ("Y", y), ("Z", z)) if v is None]
        if missing:
            return fix(f"A movement needs all of X, Y, Z. Missing: {', '.join(missing)}.")
        for name, v, lo, hi in (
            ("X", x, XMIN, XMAX),
            ("Y", y, YMIN, YMAX),
            ("Z", z, ZMIN, ZMAX),
        ):
            if not (lo <= v <= hi):
                return fix(f"{name}={v} is outside the machine envelope ({lo}-{hi}).")

    # Validate a supplied feed value independently of the action label.
    if feed_rate is not None and not (FEED_RATE_MIN <= feed_rate <= FEED_RATE_MAX):
        return fix(
            f"Feed rate {feed_rate} mm/min is outside the allowed range "
            f"({FEED_RATE_MIN:g}-{FEED_RATE_MAX:g}). Please provide a value in range."
        )

    if "FEED_MOVE" in actions:
        if feed_rate is None:
            return fix(
                f"A cutting move requires a feed rate. Please specify one "
                f"(allowed: {FEED_RATE_MIN:g}-{FEED_RATE_MAX:g} mm/min), e.g. F=200."
            )
        if not (FEED_RATE_MIN <= feed_rate <= FEED_RATE_MAX):
            return fix(
                f"Feed rate {feed_rate} mm/min is outside the allowed range "
                f"({FEED_RATE_MIN:g}-{FEED_RATE_MAX:g})."
            )

    if "SPINDLE_ON" in actions:
        if direction not in {"CW", "CCW"}:
            return fix(
                "Spindle start requires a direction - specify 'clockwise' (CW) "
                "or 'counterclockwise' (CCW)."
            )
        if speed is not None and not (SPINDLE_SPEED_MIN < speed <= SPINDLE_SPEED_MAX):
            return fix(
                f"Spindle speed {speed} RPM is outside the allowed range "
                f"({SPINDLE_SPEED_MIN}-{SPINDLE_SPEED_MAX})."
            )

    return {
        "valid": True,
        "validation_message": "All requested actions passed validation.",
    }


# ============================================================
# 9. G-CODE
# ============================================================

def format_gcode_number(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".")


def generate_gcode(state: MachineState):
    if not state["valid"]:
        return {"gcode": ""}
    lines = []
    for action in state["actions"]:
        if action == "MOVE":
            lines.append(
                f"G00 X{format_gcode_number(state['x'])} "
                f"Y{format_gcode_number(state['y'])} "
                f"Z{format_gcode_number(state['z'])}"
            )
        elif action == "FEED_MOVE":
            # validate_command guarantees feed_rate is not None here.
            lines.append(
                f"G01 X{format_gcode_number(state['x'])} "
                f"Y{format_gcode_number(state['y'])} "
                f"Z{format_gcode_number(state['z'])} "
                f"F{format_gcode_number(state['feed_rate'])}"
            )
        elif action == "SPINDLE_ON":
            speed = state["spindle_speed"] if state["spindle_speed"] is not None else DEFAULT_SPINDLE_SPEED
            d = state["spindle_direction"]
            if d == "CW":
                lines.append(f"M03 S{format_gcode_number(speed)}")
            elif d == "CCW":
                lines.append(f"M04 S{format_gcode_number(speed)}")
        elif action == "SPINDLE_OFF":
            lines.append("M05")
    return {"gcode": "\n".join(lines)}


# ============================================================
# 10. ROUTERS
# ============================================================

def interpretation_router(state: MachineState):
    if state.get("aborted"):
        return "abort"
    if state.get("needs_fix"):
        return "clarify"
    return "validate"


def validation_router(state: MachineState):
    if state.get("aborted"):
        return "abort"
    if state.get("needs_fix"):
        return "clarify"
    return "approval"


def approval_router(state: MachineState):
    if state.get("aborted"):
        return "abort"
    if state.get("approved") is True:
        return "execute"
    return "clarify"


def clarification_router(state: MachineState):
    if state.get("aborted"):
        return "abort"
    if state.get("attempts", 0) >= state.get("max_attempts", MAX_CLARIFICATION_ATTEMPTS):
        return "abort"
    return "interpret"


# ============================================================
# 11. NODES
# ============================================================

def needs_clarification(state: MachineState):
    assert UI_BRIDGE is not None
    reason = state.get("fix_reason") or "I need more detail to proceed. Could you rephrase?"

    # Include the pending state so the operator knows what's already
    # understood before answering.
    summary = _format_pending_summary(state.get("prior_extraction") or {})
    if summary:
        reason = f"{reason}\n\n(Pending so far: {summary})"

    attempt = state.get("attempts", 0) + 1
    max_attempts = state.get("max_attempts", MAX_CLARIFICATION_ATTEMPTS)
    log(f"--- CLARIFICATION NEEDED (attempt {attempt} of {max_attempts}) ---")
    log(reason)

    reply = UI_BRIDGE.wait_for_clarification(reason)
    if UI_BRIDGE.was_aborted() or reply is None:
        return {"aborted": True, "result": "Command aborted while waiting for clarification."}

    conv = list(state.get("conversation", []))
    conv.append({"role": "assistant", "content": reason})
    conv.append({"role": "user", "content": reply})
    return {
        "conversation": conv,
        "attempts": attempt,
        "needs_fix": False, "fix_reason": "",
        "aborted": False,
    }


def human_approval(state: MachineState):
    assert UI_BRIDGE is not None
    log("--- HUMAN APPROVAL REQUIRED ---")
    log(f"Validation: {state['validation_message']}")
    log(f"Requested actions (in order): {' -> '.join(state['actions'])}")
    if "MOVE" in state["actions"] or "FEED_MOVE" in state["actions"]:
        log(f"Target position: X={state['x']}, Y={state['y']}, Z={state['z']}")
    if "FEED_MOVE" in state["actions"]:
        log(f"Feed rate: {state['feed_rate']} mm/min")
    if "SPINDLE_ON" in state["actions"]:
        log(
            f"Spindle will start at {state['spindle_speed']} RPM "
            f"(direction {state['spindle_direction']})"
        )
    if "SPINDLE_OFF" in state["actions"]:
        log("Spindle will stop")
    if state.get("gcode"):
        log("--- G-CODE AWAITING APPROVAL ---")
        log(UI_BRIDGE.preview_with_header(state["gcode"]))

    approved = UI_BRIDGE.wait_for_approval()
    if UI_BRIDGE.was_aborted():
        return {"approved": False, "aborted": True, "result": "Command aborted at approval."}
    if approved:
        log("Command approved.")
        return {"approved": True, "result": "Command approved by human."}

    log("Command rejected by human - asking for feedback.")
    return {
        "approved": False,
        "needs_fix": True,
        "fix_reason": (
            "You rejected the proposed plan. What would you like to change? "
            "For example: 'use F=250 instead', 'move Z to 15', or 'actually "
            "start the spindle CCW'."
        ),
    }


def execute_command(state: MachineState):
    mx, my, mz = state["machine_x"], state["machine_y"], state["machine_z"]
    spindle_on = state["spindle_on"]
    spindle_speed = state["machine_spindle_speed"]
    spindle_direction = state["machine_spindle_direction"]
    feed_rate = state["machine_feed_rate"]

    results = []
    for action in state["actions"]:
        if action == "MOVE":
            mx, my, mz = state["x"], state["y"], state["z"]
            results.append(f"Rapid move to X={mx}, Y={my}, Z={mz}.")
        elif action == "FEED_MOVE":
            mx, my, mz = state["x"], state["y"], state["z"]
            # validate_command guarantees feed_rate is not None here.
            feed_rate = state["feed_rate"]
            results.append(f"Feed move to X={mx}, Y={my}, Z={mz} at {feed_rate} mm/min.")
        elif action == "SPINDLE_ON":
            spindle_speed = state["spindle_speed"] if state["spindle_speed"] is not None else DEFAULT_SPINDLE_SPEED
            spindle_on = True
            spindle_direction = state["spindle_direction"]
            results.append(f"Spindle started at {spindle_speed} RPM ({spindle_direction}).")
        elif action == "SPINDLE_OFF":
            spindle_on, spindle_speed, spindle_direction = False, 0, None
            results.append("Spindle stopped.")

    log(f"Executed actions = {state['actions']}")
    log(f"New position = X={mx}, Y={my}, Z={mz}")
    if UI_BRIDGE is not None and state.get("gcode"):
        UI_BRIDGE.emit("gcode", state["gcode"])

    return {
        "machine_x": mx, "machine_y": my, "machine_z": mz,
        "spindle_on": spindle_on,
        "machine_spindle_speed": spindle_speed,
        "machine_feed_rate": feed_rate,
        "machine_spindle_direction": spindle_direction,
        "result": " ".join(results) if results else "Nothing executed.",
    }


def abort_command(state: MachineState):
    attempts = state.get("attempts", 0)
    max_attempts = state.get("max_attempts", MAX_CLARIFICATION_ATTEMPTS)
    msg = (
        f"Too many clarification attempts ({attempts}). Command aborted."
        if attempts >= max_attempts else "Command aborted by operator."
    )
    log("--- COMMAND ABORTED ---")
    log(msg)
    return {"approved": False, "aborted": True, "result": msg}


# ============================================================
# 12. GRAPH
# ============================================================

def build_graph():
    g = StateGraph(MachineState)
    g.add_node("interpret", interpret_command)
    g.add_node("interpret_clarification", interpret_clarification)
    g.add_node("validate", validate_command)
    g.add_node("clarify", needs_clarification)
    g.add_node("generate_gcode", generate_gcode)
    g.add_node("approval", human_approval)
    g.add_node("execute", execute_command)
    g.add_node("abort", abort_command)

    g.add_edge(START, "interpret")

    g.add_conditional_edges("interpret", interpretation_router, {
        "validate": "validate",
        "clarify": "clarify",
        "abort": "abort",
    })
    g.add_conditional_edges("interpret_clarification", interpretation_router, {
        "validate": "validate",
        "clarify": "clarify",
        "abort": "abort",
    })
    g.add_conditional_edges("validate", validation_router, {
        "approval": "generate_gcode",
        "clarify": "clarify",
        "abort": "abort",
    })
    g.add_edge("generate_gcode", "approval")
    g.add_conditional_edges("approval", approval_router, {
        "execute": "execute",
        "clarify": "clarify",
        "abort": "abort",
    })
    g.add_conditional_edges("clarify", clarification_router, {
        "interpret": "interpret_clarification",
        "abort": "abort",
    })

    g.add_edge("execute", END)
    g.add_edge("abort", END)
    return g


memory = InMemorySaver()
app_graph = build_graph().compile(checkpointer=memory)
THREAD_CONFIG = {"configurable": {"thread_id": "cnc_operator_1"}}


# ============================================================
# 13. VISUALIZATION
# ============================================================

def draw_workpiece(ax):
    x0, x1, y0, y1, z0, z1 = 20, 80, 20, 80, 0, 20
    ax.plot([x0, x1, x1, x0, x0], [y0, y0, y1, y1, y0], [z0] * 5)
    ax.plot([x0, x1, x1, x0, x0], [y0, y0, y1, y1, y0], [z1] * 5)
    for (px, py) in [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]:
        ax.plot([px, px], [py, py], [z0, z1])


def draw_machine(ax, mx, my, mz, spindle_on, spindle_speed, feed_rate, status="READY"):
    ax.clear()
    ax.set_xlim(XMIN, XMAX)
    ax.set_ylim(YMIN, YMAX)
    ax.set_zlim(ZMIN, ZMAX)
    ax.set_xlabel("X Axis")
    ax.set_ylabel("Y Axis")
    ax.set_zlabel("Z Axis")
    ax.set_title("Virtual CNC Operator Training Simulator")
    draw_workpiece(ax)
    ax.scatter([mx], [my], [mz], s=200)
    ax.plot([mx, mx], [my, my], [mz, 0])
    ax.text(mx, my, mz + 5, f"Tool\nX={mx:.1f}\nY={my:.1f}\nZ={mz:.1f}")
    ax.text2D(0.02, 0.95, f"STATUS: {status}", transform=ax.transAxes)
    ax.text2D(0.02, 0.91,
              f"Tool Position: X={mx:.1f}  Y={my:.1f}  Z={mz:.1f}",
              transform=ax.transAxes)
    ax.text2D(0.02, 0.87,
              f"Spindle: {'ON' if spindle_on else 'OFF'} ({spindle_speed:.0f} RPM)",
              transform=ax.transAxes)
    ax.text2D(0.02, 0.83,
              f"Feed Rate: {feed_rate:.0f} mm/min",
              transform=ax.transAxes)
    ax.view_init(elev=25, azim=-60)


# ============================================================
# 14. WORKER
# ============================================================

def run_one_command(user_command: str, machine: dict) -> None:
    assert UI_BRIDGE is not None
    state: MachineState = {
        "user_command": user_command,
        "conversation": [{"role": "user", "content": user_command}],
        "attempts": 0,
        "max_attempts": MAX_CLARIFICATION_ATTEMPTS,
        "aborted": False,
        "needs_fix": False, "fix_reason": "",
        "prior_extraction": {},
        "actions": [],
        "x": None, "y": None, "z": None,
        "spindle_speed": None, "feed_rate": None, "spindle_direction": None,
        "valid": False, "validation_message": "",
        "approved": False,
        "machine_x": machine["x"],
        "machine_y": machine["y"],
        "machine_z": machine["z"],
        "machine_spindle_speed": machine["spindle_speed"],
        "machine_feed_rate": machine["feed_rate"],
        "spindle_on": machine["spindle_on"],
        "machine_spindle_direction": machine["spindle_direction"],
        "gcode": "", "result": "",
    }
    try:
        final_state = app_graph.invoke(state, config=THREAD_CONFIG)
        UI_BRIDGE.emit("graph_done", final_state)
    except Exception as e:
        UI_BRIDGE.emit("error", str(e))


# ============================================================
# 15. TK APPLICATION
# ============================================================

class CNCSimulatorApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Virtual CNC Operator Training Simulator")
        self.root.geometry("1320x820")
        self.event_queue: "queue.Queue" = queue.Queue()
        self.worker: Optional[threading.Thread] = None
        self.awaiting_clarification = False
        self.awaiting_approval = False
        self.machine = {
            "x": 0.0, "y": 0.0, "z": 0.0,
            "spindle_on": False, "spindle_speed": 0.0,
            "spindle_direction": None,
            "feed_rate": 0.0,
            "status": "READY",
        }
        self._build_ui()
        self._install_bridge()
        self._redraw()
        self._poll_events()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)

        left = ttk.Frame(main)
        left.pack(side="left", fill="both", expand=True)

        self.fig = Figure(figsize=(8, 7))
        self.ax = self.fig.add_subplot(111, projection="3d")
        self.canvas = FigureCanvasTkAgg(self.fig, master=left)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

        right = ttk.Frame(main, width=480)
        right.pack(side="right", fill="y", padx=(8, 0))
        right.pack_propagate(False)

        ttk.Label(right, text="Operator command / reply:").pack(anchor="w")
        self.cmd_entry = ttk.Entry(right, width=46)
        self.cmd_entry.pack(fill="x", pady=(0, 6))
        self.cmd_entry.bind("<Return>", lambda e: self.on_submit())

        self.submit_btn = ttk.Button(right, text="Submit", command=self.on_submit)
        self.submit_btn.pack(fill="x")

        ttk.Button(right, text="Abort current interaction",
                   command=self._on_abort).pack(fill="x", pady=(4, 0))

        self.approval_frame = ttk.LabelFrame(right, text="Approval Required")
        ttk.Button(self.approval_frame, text="Approve (y)",
                   command=lambda: self._respond_approval(True)).pack(
            side="left", expand=True, fill="x", padx=2, pady=4)
        ttk.Button(self.approval_frame, text="Reject (n)",
                   command=lambda: self._respond_approval(False)).pack(
            side="left", expand=True, fill="x", padx=2, pady=4)

        header = ttk.Frame(right)
        header.pack(fill="x", pady=(10, 0))
        ttk.Label(header, text="Approved G-code:",
                  font=("TkDefaultFont", 10, "bold")).pack(side="left")
        ttk.Button(header, text="Clear", width=6,
                   command=self._clear_gcode).pack(side="right")

        gf = ttk.Frame(right)
        gf.pack(fill="both", expand=True, pady=(4, 0))
        self.gcode_text = tk.Text(
            gf, height=14, width=46, wrap="none",
            font=("Courier", 11),
            bg="#1e1e1e", fg="#d4d4d4", insertbackground="white",
        )
        gs = ttk.Scrollbar(gf, orient="vertical", command=self.gcode_text.yview)
        self.gcode_text.configure(yscrollcommand=gs.set)
        self.gcode_text.pack(side="left", fill="both", expand=True)
        gs.pack(side="right", fill="y")

        ghs = ttk.Scrollbar(right, orient="horizontal", command=self.gcode_text.xview)
        self.gcode_text.configure(xscrollcommand=ghs.set)
        ghs.pack(fill="x")

        self._init_gcode_pane()

        ttk.Label(right, text="Chat / Log:").pack(anchor="w", pady=(10, 0))
        lf = ttk.Frame(right)
        lf.pack(fill="both", expand=True)
        self.log_text = tk.Text(lf, height=14, state="disabled", wrap="word")
        ls = ttk.Scrollbar(lf, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=ls.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        ls.pack(side="right", fill="y")

    def _install_bridge(self):
        global UI_BRIDGE
        UI_BRIDGE = UIEventBridge(self.root, self.event_queue)
        UI_BRIDGE.gcode_header_emitted = True

    def on_submit(self):
        text = self.cmd_entry.get().strip()
        if not text:
            return

        if self.awaiting_clarification:
            self.cmd_entry.delete(0, "end")
            self._log(f"> {text}")
            self.awaiting_clarification = False
            self.submit_btn.config(state="disabled", text="Submit")
            assert UI_BRIDGE is not None
            UI_BRIDGE.submit_clarification(text)
            return

        if self.worker is not None and self.worker.is_alive():
            self._log("Previous command still running; please wait or Abort.")
            return

        self.cmd_entry.delete(0, "end")
        self._log(f"> {text}")
        self._set_status("PROCESSING")
        self._hide_approval()
        self.submit_btn.config(state="disabled", text="Submit")
        self.awaiting_approval = False

        self.worker = threading.Thread(
            target=run_one_command,
            args=(text, dict(self.machine)),
            daemon=True,
        )
        self.worker.start()

    def _respond_approval(self, approved: bool):
        assert UI_BRIDGE is not None
        self._hide_approval()
        self.awaiting_approval = False
        self._log("Approved by operator." if approved
                  else "Rejected by operator - waiting for your correction.")
        UI_BRIDGE.submit_approval(approved)

    def _on_abort(self):
        if UI_BRIDGE is None:
            return
        UI_BRIDGE.submit_abort()
        self._hide_approval()
        self.awaiting_approval = False
        self.awaiting_clarification = False
        self.submit_btn.config(state="normal", text="Submit")
        self._log("Abort requested by operator.")

    def _on_close(self):
        if UI_BRIDGE is not None:
            UI_BRIDGE.submit_abort()
        self.root.destroy()

    def _poll_events(self):
        try:
            while True:
                evt, payload = self.event_queue.get_nowait()
                self._handle_event(evt, payload)
        except queue.Empty:
            pass
        self.root.after(50, self._poll_events)

    def _handle_event(self, evt, payload):
        if evt == "log":
            self._log(payload)
        elif evt == "gcode":
            self._append_gcode_block(payload)
        elif evt == "needs_approval":
            self.awaiting_approval = True
            self.awaiting_clarification = False
            self._set_status("AWAITING APPROVAL")
            self.submit_btn.config(state="disabled")
            self._show_approval()
        elif evt == "needs_clarification":
            self.awaiting_approval = False
            self.awaiting_clarification = True
            self._hide_approval()
            self._set_status("AWAITING OPERATOR INPUT")
            self.submit_btn.config(state="normal", text="Reply")
            self.cmd_entry.focus_set()
        elif evt == "graph_done":
            self.awaiting_approval = False
            self.awaiting_clarification = False
            self._hide_approval()
            self._apply_final_state(payload)
            self.submit_btn.config(state="normal", text="Submit")
        elif evt == "error":
            self.awaiting_approval = False
            self.awaiting_clarification = False
            self._log(f"ERROR: {payload}")
            self._set_status("ERROR")
            self.submit_btn.config(state="normal", text="Submit")
            self._hide_approval()

    def _apply_final_state(self, fs):
        self.machine.update({
            "x": fs["machine_x"], "y": fs["machine_y"], "z": fs["machine_z"],
            "spindle_on": fs["spindle_on"],
            "spindle_speed": fs["machine_spindle_speed"],
            "spindle_direction": fs.get("machine_spindle_direction"),
            "feed_rate": fs.get("machine_feed_rate", 0.0),
        })

        if fs.get("aborted"):
            status = "ABORTED"
        elif fs.get("approved"):
            status = "EXECUTED"
        elif fs.get("valid"):
            status = "CANCELLED"
        else:
            status = "INCOMPLETE"

        self._set_status(status)
        self._log("--- RESULT ---")
        self._log(fs.get("result", ""))
        self._log(f"Current machine position: X={self.machine['x']}, "
                  f"Y={self.machine['y']}, Z={self.machine['z']}")
        self._log(f"Spindle: {'ON' if self.machine['spindle_on'] else 'OFF'} "
                  f"({self.machine['spindle_speed']} RPM)")
        self._log(f"Feed Rate: {self.machine['feed_rate']} mm/min")
        self._redraw()

    def _set_status(self, status: str):
        self.machine["status"] = status
        self._redraw()

    def _redraw(self):
        draw_machine(self.ax,
                     self.machine["x"], self.machine["y"], self.machine["z"],
                     self.machine["spindle_on"], self.machine["spindle_speed"],
                     self.machine["feed_rate"], self.machine["status"])
        self.canvas.draw_idle()

    def _show_approval(self):
        self.approval_frame.pack(fill="x", pady=6, after=self.submit_btn)

    def _hide_approval(self):
        self.approval_frame.pack_forget()

    def _init_gcode_pane(self):
        self.gcode_text.config(state="normal")
        self.gcode_text.delete("1.0", "end")
        self.gcode_text.insert("1.0", GCODE_PROGRAM_HEADER + "\n")
        self.gcode_text.config(state="disabled")
        if UI_BRIDGE is not None:
            UI_BRIDGE.gcode_header_emitted = True

    def _append_gcode_block(self, gcode: str):
        if not gcode:
            return
        self.gcode_text.config(state="normal")
        cur = self.gcode_text.get("1.0", "end-1c")
        if cur and not cur.endswith("\n"):
            self.gcode_text.insert("end", "\n")
        self.gcode_text.insert("end", gcode)
        n = int(self.gcode_text.index("end-1c").split(".")[0])
        if n > 800:
            self.gcode_text.delete("1.0", f"{n - 800}.0")
        self.gcode_text.see("end")
        self.gcode_text.config(state="disabled")

    def _clear_gcode(self):
        self._init_gcode_pane()

    def _log(self, msg: str):
        self.log_text.config(state="normal")
        self.log_text.insert("end", str(msg) + "\n")
        self.log_text.see("end")
        self.log_text.config(state="disabled")


# ============================================================
# 16. ENTRY POINT
# ============================================================

if __name__ == "__main__":
    root = tk.Tk()
    CNCSimulatorApp(root)
    root.mainloop()