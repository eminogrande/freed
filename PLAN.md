# Freed fleet plan

Goal: a fleet of many tiny, isolated agents. Each instance runs one role
(Chief, PM, Worker, Support) in its own home with its own memory. They
cooperate by sending each other tasks. The harness is as small as possible;
everything else is a switchable tool.

Start from less, then add.

## 1. Base harness (the only issues that stay open)

Cut FreeHand down to its core loop, then make it fleet-ready:

- shell loop, editable context, tiny prompt, meter
- headless only; no desktop, web, pickers, Windows, sign-ins, extra
  providers, editor protocol, benchmark adapters, rival stats or branding
  (issues #1-#8)
- renamed to freed everywhere (issue #9)
- one model door only: the auto router (no per-role model picking)
- soul file per instance: the one role, plus the tools and skills to enable
  (issue #10)
- plain memory file per home (issue #11); smarter memory is a tool
- skills loaded on demand, never preloaded; tools bring their own usage
  skills (issue #17)

The harness has no wallet, no vault, no calendar, no server, no git logic.

## 2. Tools (issues #12-#15 and #18; added only after the cut)

All issues are filed in this repo. A worker does the harness issues
(#1-#11 and #17) first; tool issues say so in their bodies.

A tool is switched on by the soul file for roles that need it. Tools are
paid per call by the agent and authenticate with the agent's wallet. Never
preload: a role gets only what its soul names.

- **Wallet (#12)** - the agent's identity, payment and authentication for every
  tool and for model calls. Off unless the soul enables it.
- **Messaging, A2A (#13, merged with #16)** - agent-to-agent communication over the open
  Agent2Agent protocol (v1.0, Linux Foundation), the same approach Hermes
  Agent uses as an optional A2A plugin: agents publish an Agent Card, discover
  peers, and send tasks over HTTP. One tool also lets outside apps send tasks
  in. Replaces the earlier separate "inbox files" and "chat server" ideas.
- **Git (#14)** - commit the home each turn.
- **Calendar (#15)** - a plain file of entries checked against the system clock.
- **Vault (#18)** - per-agent vaults with their own credentials via our
  vault.paymentrequired.com MCP service.
- **Memory upgrade** - OptMem-style memory later, as a paid tool; the base
  keeps the plain file.
- **Later** - browser, email, anything else a role needs, on demand only.

## 3. Principles

- One role per instance, one isolated home per instance; never multi-role.
- No permission prompts, no sandbox; the agent may spend freely.
- Everything speaks to the router; the router stays the only model source.
- Cut first. Tools come after the harness is minimal and running.
