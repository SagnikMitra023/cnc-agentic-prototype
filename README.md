# CNC Agentic Prototype

### Agentic AI-Based Natural Language Interface for CNC Machining and Intelligent Machine Control

## 1. Project Overview

The CNC Agentic Prototype is an intelligent manufacturing project focused on developing an AI-driven interface for interpreting natural-language machining instructions and translating them into structured machine-control commands.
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
The system integrates Large Language Models (LLMs), agentic workflows, deterministic command validation, and CNC control technologies to establish an intuitive yet controlled interaction between human operators and CNC machinery.

Developed using Python and LangGraph, the architecture separates probabilistic language interpretation from deterministic command validation and G-code generation. A Human-in-the-Loop (HITL) mechanism ensures that generated machining commands undergo approval before execution.

The current development focuses on LinuxCNC simulation testing, with further integration into robotic systems through ROS 2.

## 2. Project Objectives

- Develop an intelligent natural-language interface for CNC machining.
- Translate operator instructions into structured machining commands.
- Implement agentic workflows for instruction interpretation and state management.
- Ensure deterministic command validation and controlled G-code generation.
- Incorporate Human-in-the-Loop approval for machine operations.
- Evaluate generated G-code through LinuxCNC simulation.
- Explore integration with robotic systems and intelligent manufacturing environments.

## 3. System Architecture

The proposed architecture follows a modular workflow:

```text
           Operator Input
                 |
                 v
     Natural Language Interface
                 |
                 v
        LangGraph Agentic
             Workflow
                 |
                 v
      Instruction Interpretation
                 |
                 v
       Structured Command Model
                 |
                 v
       Deterministic Validation
                 |
                 v
       Human Approval Interface
                 |
                 v
         G-code Generation
                 |
                 v
          LinuxCNC Interface
                 |
                 v
        CNC Simulation Testing
```

The architecture distinguishes between LLM-based instruction interpretation and deterministic machine-control logic to improve predictability and control.

## 4. Technology Stack

| Component | Technology |
|---|---|
| Programming Language | Python 3.13 |
| Agentic Framework | LangGraph |
| Large Language Model | Ollama – Llama 3.2 (3B) |
| Data Validation | Pydantic |
| Workflow Management | LangGraph StateGraph |
| User Interface | Tkinter |
| Visualization | Matplotlib |
| CNC Control | LinuxCNC |
| Robotics Integration | ROS 2 |
| Testing | Pytest |
<<<<<<< HEAD
| Version Control | Git / GitLab |
=======
| Version Control | Git / GitLab / GitHub |
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c

## 5. Current Implementation

### 5.1 Agentic Workflow

- LangGraph-based workflow for managing instruction-processing stages.
- State management for maintaining command execution context.
- LLM-based interpretation of natural-language machining instructions.
- Structured command generation.

### 5.2 Command Validation and Control

- Pydantic-based structured command representation.
- Deterministic validation of generated machine instructions.
- Configurable operating limits for X, Y and Z axes.
- Feed-rate and spindle-speed constraints.
- Human approval mechanism before command execution.
- Field-aware validation to prevent unsupported command parameters.

### 5.3 G-code Generation

The prototype generates structured G-code from validated machining instructions.

Currently supported operations include:

| Command | Function |
|---|---|
| MOVE | Linear axis movement |
| FEED_MOVE | Movement with specified feed rate |
| SPINDLE_ON | Spindle activation |
| SPINDLE_OFF | Spindle deactivation |

The current implementation focuses on basic linear movements and spindle control.

### 5.4 LinuxCNC Simulation Testing

Generated G-code is being tested within the LinuxCNC simulation environment.

The testing phase focuses on:

- G-code compatibility.
- Command execution behaviour.
- Validation of generated machine instructions.
- Evaluating the interface between the AI-based command-generation workflow and CNC control software.

Further development will focus on improving system integration and machine-state feedback.

### 5.5 ROS 2 Integration

<<<<<<< HEAD
The project is also being extended towards integration with robotic systems using ROS 2.
=======
The project is being extended towards integration with robotic systems using ROS 2.
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c

The objective is to explore communication between the intelligent command-processing architecture and robotic control systems, enabling further development towards intelligent and interconnected manufacturing environments.

## 6. Repository Structure

```text
cnc-agentic-prototype/
│
├── G_code_generator/
<<<<<<< HEAD
│
├── tests/
│
=======
├── tests/
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c
├── tools/
│   ├── diagram.py
│   └── measure_parameter.py
│
├── figure_1_architecture.*
<<<<<<< HEAD
│
├── main.py
│
=======
├── main.py
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c
├── requirements.txt
├── .gitignore
└── README.md
```

<<<<<<< HEAD
*Note: The repository structure is subject to change as development progresses.*
=======
*The repository structure is subject to change as development progresses.*
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c

## 7. Installation and Setup

### Prerequisites

- Python 3.13
- Git
- Ollama
- LinuxCNC for simulation testing

### Clone the Repository

```bash
<<<<<<< HEAD
git clone git@gitlab.com:SagnikMitra023/cnc-agentic-prototype.git

=======
git clone git@github.com:YOUR_USERNAME/cnc-agentic-prototype.git
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c
cd cnc-agentic-prototype
```

### Create a Virtual Environment

```bash
python -m venv .venv
```

<<<<<<< HEAD
Activate the environment:

=======
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c
**Windows (Git Bash):**

```bash
source .venv/Scripts/activate
```

**Linux:**

```bash
source .venv/bin/activate
```

### Install Dependencies

```bash
pip install -r requirements.txt
```

### Configure Ollama

<<<<<<< HEAD
Pull the required language model:

=======
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c
```bash
ollama pull llama3.2:3b
```

<<<<<<< HEAD
Ensure that Ollama is running before starting the application.
=======
Ensure Ollama is running before starting the application.
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c

### Run the Prototype

```bash
python main.py
```

<<<<<<< HEAD
*The execution instructions may need adjustment as the project entry point and environment configuration evolve.*
=======
*Execution instructions may require adjustment as the project entry point and environment configuration evolve.*
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c

## 8. Testing

The project uses Pytest for testing individual components.

Run the test suite using:

```bash
pytest -v
```

<<<<<<< HEAD
LinuxCNC simulation testing is performed separately to evaluate the generated G-code and its execution behaviour.
=======
LinuxCNC simulation testing is performed separately to evaluate generated G-code and its execution behaviour.
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c

## 9. Development Roadmap

- [x] Initial LangGraph agentic workflow.
- [x] Natural-language instruction interpretation.
- [x] Structured command representation.
- [x] Deterministic command validation.
- [x] Human-in-the-Loop approval mechanism.
- [x] Basic G-code generation.
- [x] Initial LinuxCNC simulation testing.
- [ ] Expanded G-code operation support.
- [ ] Improved CNC integration and machine-state feedback.
- [ ] ROS 2 integration with robotic systems.
- [ ] Advanced machining process validation.
- [ ] Digital-twin-based simulation and monitoring.
- [ ] Closed-loop intelligent manufacturing control.

## 10. Future Research Directions

<<<<<<< HEAD
Potential research and development directions include:

=======
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c
- Agentic AI for intelligent manufacturing.
- Context-aware machining instruction interpretation.
- AI-assisted process planning and optimization.
- Integration of CNC and robotic control systems.
- Digital twins for manufacturing process simulation.
- Intelligent machine monitoring and feedback.
- Human-machine collaboration in Industry 4.0 environments.

## 11. Safety Considerations

This project is an experimental research prototype.

<<<<<<< HEAD
Generated machine instructions undergo deterministic validation and human approval before execution. However, simulation testing alone does not establish physical machine safety.
=======
Generated machine instructions undergo deterministic validation and human approval before execution. Simulation testing alone does not establish physical machine safety.
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c

Physical deployment requires additional validation, machine-specific safety interlocks, collision checking, emergency-stop provisions, and controlled commissioning.

## 12. Project Status

**Status: Active Development**

The prototype is currently undergoing LinuxCNC simulation testing, with further development focused on robotic integration and intelligent manufacturing applications.

## 13. Author

**Sagnik Mitra**

Production Engineering | AI/ML | Robotics | Intelligent Manufacturing

<<<<<<< HEAD
GitLab: [SagnikMitra023](https://gitlab.com/SagnikMitra023)

---

*This repository documents an ongoing engineering and research project exploring the convergence of Agentic AI, CNC machining, robotics, and intelligent manufacturing.*
=======


---

*This repository documents an ongoing engineering and research project exploring the convergence of Agentic AI, CNC machining, robotics, and intelligent manufacturing.*
>>>>>>> d4e09800ad29894336bc30a199954ee781762d9c
