# Supervisor graph (generated)

Generated from `services/agents/app/agents/supervisor/graph.py` by `scripts/draw_supervisor_graph.py`; CI fails if it drifts from the code. Dotted arrows are the conditional edges chosen by `route_next` (LLD section 4).

```mermaid
---
config:
  flowchart:
    curve: linear
---
graph TD;
	__start__([<p>__start__</p>]):::first
	supervisor(supervisor)
	requirement(requirement)
	sourcing(sourcing)
	screening(screening)
	quality(quality)
	replan(replan)
	escalate(escalate)
	approval(approval)
	stop(stop)
	remember(remember)
	__end__([<p>__end__</p>]):::last
	__start__ --> supervisor;
	approval --> remember;
	escalate --> approval;
	quality --> supervisor;
	replan --> supervisor;
	requirement --> supervisor;
	screening --> supervisor;
	sourcing --> supervisor;
	supervisor -.-> approval;
	supervisor -.-> escalate;
	supervisor -.-> quality;
	supervisor -.-> replan;
	supervisor -.-> requirement;
	supervisor -.-> screening;
	supervisor -.-> sourcing;
	supervisor -.-> stop;
	remember --> __end__;
	stop --> __end__;
	classDef default fill:#f2f0ff,line-height:1.2
	classDef first fill-opacity:0
	classDef last fill:#bfb6fc
```
