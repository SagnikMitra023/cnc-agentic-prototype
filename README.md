# CNC Agentic Prototype

Turns natural-language machining instructions into validated G-code, using a local LLM and human approval.

**Example:** `Start the spindle clockwise at 1500 rpm and cut to X=10 Y=20 Z=5 at F=200`

```gcode
G21
G90
M03 S1500
G01 X10 Y20 Z5 F200
```

The LLM only interprets the instruction. Fixed Python rules check the limits and write the G-code, and nothing runs in the built-in simulator until the operator approves it.

> **Status:** experimental prototype for simulation. Do not use it to control a real machine.

## Features

- **Natural-language input**, processed locally with Ollama; no cloud service needed
- **Clarification dialogue:** if something is missing or out of range, the program asks and keeps what it already understood
- **Rule-based validation** of axis limits, feed rate, spindle speed and spindle direction
- **Human approval** of the G-code before every execution; a rejected plan can be corrected in the dialogue
- **Virtual CNC display** with tool position, spindle state, G-code and message log

## How it works

```mermaid
flowchart TD
  O[Operator instruction] --> I["Interpret (LLM)"]
  I --> V["Validate (Python rules)"]
  V -->|valid| G["Generate G-code (Python)"]
  G --> A{Operator approves?}
  A -->|yes| E[Execute in the simulator]
  V -->|missing or out of range| C[Ask the operator]
  A -->|no| C
  C -->|reply| I
  C -->|aborted or 8 attempts| X[Abort]
```

The workflow is a LangGraph state machine. The LLM must answer in a fixed Pydantic format, and values found directly in the operator's text take priority over the LLM's values.

## Supported commands

| Action | G-code | Needs |
| --- | --- | --- |
| Rapid move (`MOVE`) | `G00` | X, Y, Z |
| Cutting move (`FEED_MOVE`) | `G01` | X, Y, Z and feed rate |
| Start spindle (`SPINDLE_ON`) | `M03` clockwise, `M04` counterclockwise | Direction; without a speed, 1000 RPM is used |
| Stop spindle (`SPINDLE_OFF`) | `M05` | |

One command can contain one movement, optionally combined with starting or stopping the spindle.

| Limit | Range |
| --- | --- |
| X, Y, Z | 0 to 100 mm |
| Feed rate | 10 to 500 mm/min |
| Spindle speed | above 1000, up to 10,000 RPM |

The limits are set at the top of `G_code_generator/main.py`.

## Technology

| Purpose | Tool |
| --- | --- |
| Language | Python 3.13 |
| Workflow | LangGraph |
| Language model | Qwen 2.5 (3B), run locally with Ollama |
| Structured output | Pydantic |
| Interface and display | Tkinter, Matplotlib |
| Tests | Pytest |

## Installation

Requires Python 3.13, Git and [Ollama](https://ollama.com). On Linux, also install Tkinter with `sudo apt install python3-tk`.

```bash
git clone https://github.com/SagnikMitra023/cnc-agentic-prototype.git
cd cnc-agentic-prototype
python -m venv .venv
```

Activate the environment:

| System | Command |
| --- | --- |
| Windows PowerShell | `.venv\Scripts\Activate.ps1` |
| Windows Git Bash | `source .venv/Scripts/activate` |
| Linux | `source .venv/bin/activate` |

Install the packages and the language model:

```bash
pip install langgraph langchain-ollama pydantic matplotlib pytest
ollama pull qwen2.5:3b
```

## Run

Ollama must be running.

```bash
cd G_code_generator
python main.py
```

Type an instruction, answer any questions, then approve or reject the G-code.

## Repository structure

```text
cnc-agentic-prototype/
├── G_code_generator/
│   ├── main.py                     complete application
│   ├── figure_1_architecture.jpg   diagram of the first version
│   ├── tests/                      automatic tests and evaluation set
│   └── tools/
│       ├── diagram.py              draws the architecture figure
│       └── measure_parser.py       measures the LLM's accuracy and speed
├── .gitignore
└── README.md
```

## Testing

```bash
cd G_code_generator
pytest -v
```

Part of the test suite was written for the first version, which rejected incomplete commands instead of asking for clarification. Those tests currently fail and need to be updated.

`python tools/measure_parser.py` checks the LLM against 21 example instructions.

**LLM results of the first version,** measured with Llama 3.2 (3B). They have not been repeated with Qwen 2.5 yet.

| Measure | Result |
| --- | --- |
| Actions recognised (F1 score) | 0.93 |
| Values read correctly, per field | 95 to 100% |
| Typical response time | 5.4 s |

## Known limitations

- If a value is missing, the LLM may invent one, for example a Z coordinate. The first version blocked this; the current version does not yet. **Always compare the G-code with your instruction before approving.**
- Only straight movements and spindle control are supported: no arcs, tool changes, coolant or work offsets.
- There is no collision check.
- LinuxCNC and ROS 2 are not connected yet. Generated G-code is tested in the LinuxCNC simulator separately.

## Roadmap

- [x] Natural-language interpretation with LangGraph
- [x] Rule-based validation and G-code generation
- [x] Human approval
- [x] Clarification dialogue
- [x] First G-code tests in the LinuxCNC simulator
- [ ] Block values that the operator did not state
- [ ] Update the tests for the clarification dialogue
- [ ] Repeat the LLM measurements with Qwen 2.5
- [ ] More G-code operations
- [ ] Direct LinuxCNC connection with machine-state feedback
- [ ] ROS 2 integration with robotic systems
- [ ] Digital twin for simulation and monitoring

## Safety

Validation, human approval and simulation do not make a physical machine safe. Real use would also need collision checking, machine-specific interlocks, an emergency stop and controlled commissioning.

## Author

**Sagnik Mitra**, Production Engineering, AI/ML, Robotics and Intelligent Manufacturing

[GitHub](https://github.com/SagnikMitra023) · [GitLab](https://gitlab.com/SagnikMitra023)
