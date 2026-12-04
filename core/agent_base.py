"""
Base class for plug-in agents.

To add an agent: create a file in /agents that defines AGENT = YourAgent().
The orchestrator discovers it automatically and adds it to its routing list.
"""
from dataclasses import dataclass, field


@dataclass
class TurnContext:
    conversation_id: str
    turn: int
    message: str                 # customer message, already PII-masked
    memory: dict                 # memory pack (facts + summary), already updated by rule_extract
    prev_reply: str              # the bot's previous reply
    changes: list                # what rule_extract learned from this message
    log: callable                # log(kind, title, detail=None, ms=None)


@dataclass
class AgentResult:
    tool_results: dict = field(default_factory=dict)  # shown to the LLM; the only allowed numbers
    instructions: str = ""                             # what the LLM should do this turn
    mock_reply: str = ""                               # deterministic reply for MOCK mode / fallback
    cards: list = field(default_factory=list)          # vehicle cards for the UI
    appointment: dict = None                           # booking confirmation card
    payment: dict = None                               # finance estimate / document checklist card
    summary_note: str = ""                             # bullet for the rule-based summary
    handoff: str = None                                # e.g. "Sales Manager" -> human takes over


class Agent:
    order = 99                    # display order in the UI
    name = "base"                 # internal id
    label = "Base Agent"          # badge shown in the chat
    description = ""              # used by the orchestrator's LLM router
    keywords = {}                 # {"regex": weight} for the fast keyword router
    system_prompt = ""            # short role prompt for the LLM

    async def act(self, ctx: TurnContext) -> AgentResult:
        raise NotImplementedError
