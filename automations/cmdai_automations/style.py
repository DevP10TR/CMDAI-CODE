"""How the automations windows look."""

STYLE = """
/* Automations: same chrome as the MCP window, with room for the settings. */
#modal-dialog.automations-dialog {
    width: 94;
    max-width: 94%;
    height: auto;
    max-height: 88%;
}

#modal-dialog.automations-dialog #modal-list {
    height: auto;
    max-height: 26;
}

#automations-info {
    height: auto;
    max-height: 8;
    border-top: solid #21262d;
    color: #8b949e;
}

#modal-dialog.automation-pick {
    width: 78;
}

#modal-dialog.automation-calendar {
    width: 48;
}

#calendar-month {
    height: 2;
    padding: 0 1;
}

#calendar-back, #calendar-next {
    width: 5;
    text-align: center;
    color: #8b949e;
}

#calendar-name {
    width: 1fr;
    text-align: center;
}

#calendar-days {
    width: 42;
    height: auto;
    margin: 0 1 1 1;
}

#modal-dialog.automation-folders {
    width: 76;
}

#background-text, #request-note {
    height: auto;
    padding: 0 1;
    margin-bottom: 1;
}

#question-scroll {
    height: auto;
    max-height: 20;
}

#request-text {
    margin: 0 1 1 1;
}

#folder-path {
    height: auto;
    margin-bottom: 1;
}

/* Automations pages: the look of /settings. */
AutomationsModal, AutomationFormModal, _DetailModal, _ResultModal {
    width: 100%;
    height: 100%;
    align: center top;
    background: #000000;
}

#automations-tabs {
    height: 1;
    background: #0d1117;
}

.automations-tab {
    width: 1fr;
    height: 1;
    text-align: center;
    background: #0d1117;
    color: #8b949e;
}

.automations-tab.is-active {
    background: #1c2430;
    color: #79c0ff;
    text-style: bold;
}

#automations-body {
    width: 100%;
    height: 1fr;
    align: center top;
    padding: 1 2 0 2;
}

#automations-column {
    width: 100%;
    max-width: 104;
    height: 100%;
}

#automations-head {
    height: 2;
    border-bottom: solid #21262d;
    margin-bottom: 1;
}

#automations-title {
    width: 1fr;
    padding: 0 1;
}

#automations-esc {
    width: auto;
    padding: 0 1;
}

#f-name, #f-name:focus {
    width: 1fr;
    height: 1;
    min-height: 1;
    margin: 0 1 1 1;
    background: #0d1117;
    background-tint: transparent;
    border: none;
    padding: 0 1;
    color: #e6edf3;
}

#f-name:focus {
    background: #1c2430;
}

#automations-scroll {
    height: 1fr;
    scrollbar-size-vertical: 0;
}

_Section {
    height: 2;
}

_Rows, _Rows:focus {
    height: auto;
    max-height: 200;
    border: none;
    padding: 0;
    margin-bottom: 1;
    background: transparent;
    background-tint: transparent;
}

#automations-scroll _Rows > .option-list--option-highlighted {
    background: transparent !important;
    text-style: none !important;
}

#automations-scroll _Rows:focus > .option-list--option-highlighted {
    background: #1c2430 !important;
}

#f-prompt, #f-prompt:focus {
    height: 5;
    margin: 0 1 1 1;
    background: #0d1117;
    background-tint: transparent;
    border: none;
    color: #e6edf3;
    padding: 0 1;
}

#f-prompt:focus {
    background: #161b22;
}

#live {
    height: auto;
    padding: 0 2;
    margin-bottom: 1;
}

#improve {
    height: 1;
    margin: 0 1 1 1;
}

#b-improve {
    margin-left: 0;
}

/* The report and the changed files of one run. */
_ResultModal #automations-column {
    max-width: 150;
}

#result {
    height: 1fr;
}

_ResultModal #automations-scroll {
    width: 34;
    border-right: solid #21262d;
}

#result-view {
    width: 1fr;
    padding-left: 1;
}

#result-name {
    height: 2;
    padding: 0 1;
}

#diff {
    height: 1fr;
    background: transparent;
    border: none;
    padding: 0;
    scrollbar-size-vertical: 1;
    scrollbar-color: #30363d;
    scrollbar-color-hover: #484f58;
    scrollbar-color-active: #484f58;
    scrollbar-background: #000000;
}

#diff:focus {
    scrollbar-color: #58a6ff;
}

#automations-footer {
    height: auto;
    border-top: solid #21262d;
    padding: 0 1;
}

#automations-help {
    height: auto;
    min-height: 1;
    max-height: 2;
    margin-bottom: 1;
}

#automations-buttons {
    height: 1;
    margin-bottom: 1;
}

.automations-button {
    width: 1fr;
    height: 1;
    margin-left: 1;
    background: #161b22;
    color: #e6edf3;
    text-align: center;
}

/* The first of the row, so its edge meets the wide button below. */
.automations-button.is-first {
    margin-left: 0;
}

.automations-button.is-wide {
    width: 100%;
    margin: 0 0 1 0;
}

.automations-button.is-delete {
    color: #f85149;
}

.automations-button:hover {
    background: #1c2430;
}

.automations-button:focus {
    background: #253449;
    color: #ffffff;
    text-style: bold;
}

.automations-button.is-delete:focus {
    background: #da3633;
}

#automations-hints {
    height: 1;
}
"""
