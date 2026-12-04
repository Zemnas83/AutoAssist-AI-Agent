"""Plug-in agents. Every module in this folder that defines AGENT is loaded automatically."""
import importlib
import pkgutil


def load_agents():
    agents = {}
    for mod in sorted(pkgutil.iter_modules(__path__), key=lambda m: m.name):
        module = importlib.import_module(f"{__name__}.{mod.name}")
        agent = getattr(module, "AGENT", None)
        if agent is not None:
            agents[agent.name] = agent
    return dict(sorted(agents.items(), key=lambda kv: getattr(kv[1], 'order', 99)))
