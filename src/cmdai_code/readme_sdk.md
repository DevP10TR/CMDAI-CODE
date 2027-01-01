# CMDAI CODE SDK

Run the CMDAI CODE agent inside your own Python program. There is no server to
start and no port. The SDK is only the core: your program decides where the
prompt comes from and what to do with the answer.

## Requirements

- Python 3.10 or newer
- The CMDAI CODE source code on your computer (the SDK is not on PyPI)

## Install

From the CMDAI CODE folder:

```powershell
pip install -e .
```

Or, without installing, point your program at the source:

```python
import sys
sys.path.insert(0, r"C:\path\to\CMDAI CODE\src")
```

Without installing you also need the libraries: `pip install -r requirements.txt`.

## First program

```python
from cmdai_code import CMDAICode, display

with CMDAICode.create() as code:
    session = code.sessions.create(directory=".")
    display.start("CMDAI CODE SDK")
    display.show(code.sessions.stream(session.id, "What does this project do?"))
```

## Configure the model

Without settings the SDK uses the provider, model and keys you already chose in
the CMDAI CODE app (`cmdai code`, then `/models`).

To choose them in code, give both together:

```python
CMDAICode.create(provider="openrouter", model="<model id>")
```

Some provider ids: `openai`, `anthropic`, `gemini`, `deepseek`, `openrouter`,
`groq`, `mistral`, `ollama`, `lmstudio`, `local_gguf`.

A key can also come from an environment variable named `<PROVIDER>_API_KEY`:

```powershell
$env:OPENROUTER_API_KEY = "your key"
```

Do not write keys in your code.

## What the agent may do

By default it **only reads**, because nobody is there to click "Allow".

| You give | The agent |
|---|---|
| nothing | reads files and searches |
| `on_approval=function` | asks your function before it writes or runs a command |
| `mode="auto"` | writes files and runs commands without asking |

```python
def approve(tool, target):
    return input(f"Allow {tool} {target}? [y/n] ") == "y"

CMDAICode.create(on_approval=approve)
CMDAICode.create(mode="auto")
```

Your `deny` permission rules from the app apply in every mode. Use `mode="auto"`
only when you trust the prompts your program sends.

If the agent may ask you questions, answer them with
`on_question=function(question, options) -> str`. Without it the agent decides
on its own.

## Get the answer

The whole answer at once:

```python
result = code.sessions.prompt(session.id, userprompt)
print(result.response)
```

`result` also has `ok`, `error`, `tool_calls` and `cost_usd`.

Piece by piece, while the agent works:

```python
from cmdai_code import TextDelta, ToolStart, ToolEnd, TurnComplete

for event in code.sessions.stream(session.id, userprompt):
    if isinstance(event, TextDelta):
        print(event.delta, end="")
    elif isinstance(event, ToolStart):
        ...  # event.tool, event.args
    elif isinstance(event, ToolEnd):
        ...  # event.tool, event.ok, event.error, event.seconds
    elif isinstance(event, TurnComplete):
        ...  # event.ok, event.response
```

Leaving the loop early stops the agent.

## Sessions

A session remembers what was said, as long as your program runs:

```python
session = code.sessions.create(directory=r"C:\path\to\project", title="Review")
code.sessions.prompt(session.id, "Read main.py")
code.sessions.prompt(session.id, "Now explain the second function")
```

`code.sessions.list()` shows the sessions of this program. After the program
ends, `code` cannot open them again.

## The look of tools

`display` prints text and tools with one empty line between them:

```text
● Read(cmdai.py)
```

Change it with your own function:

```python
def my_line(name, target, ok, error):
    return f"-> {name}: {target}" + ("" if ok else f"  ({error})")

display.show(code.sessions.stream(session.id, userprompt), tool_line=my_line)
```

## Errors

- `result.ok` is `False` when the agent could not finish; `result.error` says why.
- `ServiceError` is raised for wrong input, such as a folder that does not exist.
- `Read-only: ... is not allowed` under a tool means the mode is the default one.
