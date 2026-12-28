"""Short messages the app sends to the model by itself, for example after an empty answer.

They start with "[System:" so that the chat, the exporter and the session list
can tell them from what the user wrote.
"""

EMPTY_AFTER_THINKING = "[System: You stopped after thinking, with no answer and no tool call. Continue: call a tool or write the answer.]"

EMPTY_AFTER_TOOLS = "[System: The tools have finished but you wrote no answer. Write it now from their results, or call another tool if something is missing.]"

ONLY_ANNOUNCED = "[System: You announced a step but did not call a tool. Call it now.]"

TOOL_FAILED = "[System: Your last tool call failed. Correct it or take another way, and finish the task.]"

TOOL_CALL_CUT_OFF = "[System: Your last tool call was cut off. Send it again, complete.]"

ANSWER_CUT_OFF = "[System: Your answer is not finished. Continue from where it stopped.]"

RECORD_PLAN = (
    '[System: The plan is not recorded yet. Record it with <tool:todo action="set" todos="step one|step two" /> '
    "and add a short summary.]"
)

START_SUBAGENT = (
    "[System: The user asked for a subagent. Start it now: "
    '<tool:subagent name="Role" system="instructions for the subagent">the task</tool:subagent>]'
)

PLANNER_HANDOFF = (
    '[System: You are the Planner. Finish the plan and call exit_plan_mode(plan="...") '
    "so that the Coder model can carry it out.]"
)

FINAL_ANSWER = "Write the final answer for the user from the tool results above. Plain Markdown, no tool calls."

REPEATED_CALL = "You already made this exact call and have its result. Use it, or do something different."

REPEATED_CALL_STOP = "You keep repeating this exact call. Stop calling tools and write the answer from what you already have."
