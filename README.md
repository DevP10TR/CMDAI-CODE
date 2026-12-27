<h1 align="center">CMDAI CODE Automations</h1>

<p align="center"><strong>Tasks the agent does for you on schedule.</strong></p>

This branch holds only the automations, an optional part of [CMDAI CODE](https://github.com/DevP10TR/CMDAI-CODE).
CMDAI CODE downloads it for you, so there is nothing to clone here.

## Install

Open `/automations` in CMDAI CODE and choose **Install**, or use **Settings → System → Automations**, or run:

```
cmdai code --automations install
```

`update` and `remove` work the same way. Removing keeps the automations you made.

## Where an automation runs

| Place | Computer | CMDAI CODE |
| --- | --- | --- |
| This computer (Windows) | must be on, with you signed in | may be closed |
| This computer (macOS, Linux) | must be on | must be open |
| GitHub | may be off | may be closed |

On Windows one entry in the Task Scheduler, named `CMDAI CODE automations`, looks once a minute whether something should
start. On GitHub the automations run in one private repository of your own, `CMDAI-Code-Cloud`.

## What is inside

| File | What it does |
| --- | --- |
| `automations.py` | Automations, their schedule, runs and results |
| `background.py` | The Windows Task Scheduler entry and the message when a run is done |
| `cloud.py`, `cloud_runner.py` | Running on GitHub |
| `window.py`, `style.py` | The `/automations` windows |
| `review.py` | The diff editor with the changes of a run |
