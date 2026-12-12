import threading
from cmdai.agent.subagents.models import SubagentTask
from cmdai.agent.subagents.orchestrator import SubagentOrchestrator
from cmdai.agent.subagents.team_board import TeamBoard


def test_team_board_tasks_and_concurrency():
    board = TeamBoard()
    t1 = board.add_task("Audit auth module")
    assert t1["success"] is True
    tid = t1["task"]["id"]

    results = []

    def _claim(role):
        results.append((role, board.claim_task(tid, role)))

    threads = [threading.Thread(target=_claim, args=(f"Agent-{i}",)) for i in range(5)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    winners = [r for r in results if r[1]["success"]]
    losers = [r for r in results if not r[1]["success"]]
    assert len(winners) == 1
    assert len(losers) == 4

    winner_role = winners[0][0]
    done = board.complete_task(tid, winner_role, result="Found 0 issues")
    assert done["success"] is True
    assert done["task"]["status"] == "done"
    assert board.list_tasks()[0]["result"] == "Found 0 issues"


def test_team_board_messages_and_broadcast():
    board = TeamBoard()
    board.send_message("Scanner", "Reviewer", "Check line 42")
    board.send_message("Scanner", "all", "Tests are green")

    assert len(board.read_messages("Tester")) == 1  # only broadcast
    assert len(board.read_messages("Tester")) == 0  # unread consumed

    rev_msgs = board.read_messages("Reviewer")
    assert len(rev_msgs) == 2
    assert rev_msgs[0]["content"] == "Check line 42"
    assert rev_msgs[1]["content"] == "Tests are green"


def test_orchestrator_team_tools_xml():
    board = TeamBoard()
    orch = SubagentOrchestrator()

    turns = {"a": 0, "b": 0}

    def model_call(history, task):
        if task.role == "Researcher":
            turns["a"] += 1
            if turns["a"] == 1:
                return (
                    '<tool:team_tasks action="add" title="Verify config" />\n'
                    '<tool:team_message to="Verifier" text="Config is in settings.py" />'
                )
            return "Research complete."
        else:
            turns["b"] += 1
            if turns["b"] == 1:
                return (
                    '<tool:team_message action="read" />\n'
                    '<tool:team_tasks action="list" />'
                )
            # Check that message and task appeared in history
            joined = "\n".join(str(m.get("content", "")) for m in history)
            assert "Config is in settings.py" in joined
            assert "Verify config" in joined
            return "Verification complete."

    t1 = SubagentTask(role="Researcher", goal="Find config", system_prompt="Research", team_board=board)
    t2 = SubagentTask(role="Verifier", goal="Verify config", system_prompt="Verify", team_board=board)

    res = orch.run_sequential([t1, t2], model_call=model_call, max_turns=3)
    assert len(res) == 2
    assert all(r.success for r in res)
