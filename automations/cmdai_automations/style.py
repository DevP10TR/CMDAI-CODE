"""How the automations windows look."""

STYLE = """
/* Automations: the same window as /models. */
#modal-dialog.automations-dialog {
    width: 82;
    max-width: 92%;
    height: auto;
    max-height: 88%;
}

#modal-dialog.automations-dialog #modal-list {
    height: auto;
    max-height: 16;
    scrollbar-size-vertical: 0;
}

#modal-dialog.automations-dialog #releases-preview {
    height: auto;
    max-height: 18;
}

#question-buttons {
    height: 1;
}

#automations-info {
    height: auto;
    max-height: 14;
    margin-top: 1;
    border-top: solid #21262d;
    color: #8b949e;
}

#calendar-month {
    width: 42;
    height: 2;
    margin-left: 18;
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
    margin-left: 18;
}

#form-line {
    height: auto;
    padding: 0 1;
    border-left: thick #30363d;
}

#request-note {
    height: auto;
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
AutomationsModal, AutomationFormModal, _DetailModal {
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

/* What the agent said at the end of the last run. */
#report {
    height: 1;
    margin-bottom: 1;
    background: transparent;
    border: none;
    padding: 0;
    scrollbar-size-vertical: 1;
    scrollbar-color: #30363d;
    scrollbar-background: #000000;
}

#report:focus {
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
