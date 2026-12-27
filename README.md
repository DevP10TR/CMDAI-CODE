<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/automations-logo-dark.svg">
  <img src="assets/automations-logo-light.svg" alt="CMDAI CODE Automations logo" width="165">
</picture>

<h1>CMDAI CODE Automations</h1>

<p><strong>Tasks the agent does for you on schedule.</strong><br>
In the terminal and in the browser, on your computer, on GitHub or on your own server.</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.10%2B-3b82f6?style=flat-square" alt="Python">
  <img src="https://img.shields.io/badge/Branch-automations-3b82f6?style=flat-square" alt="Branch automations">
  <a href="https://github.com/DevP10TR/CMDAI-CODE/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-Personal%20%2F%20Non--Commercial-52525b?style=flat-square" alt="License"></a>
</p>

<p>
  <a href="#install">Install</a> ·
  <a href="#features">Features</a> ·
  <a href="#where-an-automation-runs">Where it runs</a> ·
  <a href="#how-it-works">How it works</a>
</p>

</div>

![An automation in the browser, with the chat of its last run beside it](assets/screenshots/web.png)

> [!NOTE]
> This branch holds only the automations, an optional part of CMDAI CODE. The agent and the terminal app are on [`main`](https://github.com/DevP10TR/CMDAI-CODE/tree/main), the web UI is on [`web`](https://github.com/DevP10TR/CMDAI-CODE/tree/web).

## Install

You need CMDAI CODE. There is no need to clone this branch, CMDAI CODE downloads it:

```text
cmdai code --automations install     install the automations
cmdai code --automations update      get the newest version
cmdai code --automations remove      take them away, the automations you made stay
```

You can also install them in the terminal in `/settings` → **System** → **Automations**, or in the web UI in **Settings** → **Automations**. The start in the background, the GitHub account, updates and removal are there too.

Then open `/automations` in the terminal, or **Automations** in the web UI. Both show the same automations.

## Features

- **Your own words.** Write what the agent should do. CMDAI CODE can improve the text and the name for you.
- **Simple schedule.** One date from the calendar, every day, once a week or once a month.
- **Nothing changes behind your back.** The agent works on a copy of the project. You see the differences, then save or reject them, and you can undo a save.
- **Three kinds of project.** A folder on this computer, a project in CMDAI CODE Cloud (your private repository), or one of your repositories on GitHub. Changes to a repository become a pull request when you say so.
- **Own settings for each.** Model, project, what it may do and what happens when it finishes.
- **Countdown.** See how much time is left until the next start.
- **Report and chat.** Read what was done, or open the whole run step by step in a panel beside it.
- **Messages.** Windows tells you when a run is done, and CMDAI CODE shows what happened while you were away.

<p align="center">
  <img src="assets/screenshots/automations-terminal.png" alt="The same automation in the terminal" width="85%">
</p>

## Where an automation runs

| Place | Computer | CMDAI CODE |
| --- | --- | --- |
| This computer (Windows) | must be on, with you signed in | may be closed, if you switch that on |
| This computer (macOS, Linux) | must be on | must be open |
| GitHub | may be off | may be closed |
| Your own server or other computer | may be off, the server must be on | may be closed |

On Windows one entry in the Task Scheduler, named `CMDAI CODE automations`, looks once a minute whether something should start. You can switch it off.

On GitHub the automations run in one private repository, `cmdai-code-cloud`, on your own GitHub account. Everyone signs in to their own account, and you can connect several. You sign in with an access token that you create on github.com. The link to that page already has the needed permissions selected. The login of Git on the computer is not used. Before anything is sent you see the list of files. Files with keys and passwords stay on your computer. The API key of the chosen model is stored there as an encrypted secret.

### A repository from GitHub

Under **Project** choose **Repository on GitHub**, then the repository and its branch. Such an automation always runs on GitHub, still from `cmdai-code-cloud`, so nothing is added to your repository.

- Every run takes the newest files of the branch.
- For a private repository CMDAI CODE creates a deploy key that can only read that one repository. The agent does not get it, and it is deleted with the automation. A public repository needs no key.
- In **View changes** you choose **Open pull request** or **Reject**. The pull request is made from your computer after your click. Nothing goes straight to the branch.

You need the right to add branches there, and for a private repository also to manage it.

### Your own server

Your own server can be a rented one or your other computer that stays on. It needs Linux or macOS with SSH, Python 3.10, Git and cron. CMDAI CODE shows one line to paste there, which lets this computer in without a password. Everything on the server is in one folder, `~/.cmdai-automations`, and one line in cron. The API key of the chosen model is stored there in a file that only that user can read. The agent works with the rights of that user, so a separate user is safest. **Disconnect** removes all of it.

## How it works

```text
/automations in the terminal  ─┐
                               ├─>  automations.py  ->  a separate process for every run
Automations in the web UI     ─┘
```

```text
automations/
├── cmdai_automations/
│   ├── automations.py               automations, schedule, runs and results
│   ├── background.py                Windows Task Scheduler and messages
│   ├── cloud.py, cloud_runner.py    running on GitHub
│   ├── servers.py, server_runner.py running on an own server
│   ├── sealed.py                    encrypting the API key for GitHub
│   ├── choices.py                   the choices and their descriptions
│   ├── window.py, style.py          the terminal windows
│   ├── review.py                    the diff editor with the changes of a run
│   └── webpage.py                   the server side of the web page
└── page/
    ├── automations.js               the web page
    └── automations.css
```

The web UI has only the **Automations** button. It loads the page from `automations/page/`, so an update of this part does not need a new build of the web UI.

Your automations and their results are in `~/.cmdai/automations`, outside your projects.

## License

Personal and non-commercial use. See [LICENSE](https://github.com/DevP10TR/CMDAI-CODE/blob/main/LICENSE) for the full terms.

Copyright (c) 2026 DevP10TR. All Rights Reserved.
