# Tickets

How an agent finds, takes and opens tickets. The rules for everybody are in [CONTRIBUTING.md](../../CONTRIBUTING.md) and the [golden principles](../../docs/golden-principles.md).

## Which ticket is next

One order for all agents, the first point is the strongest:

1. **Difficulty:** Extreme, Hard, Medium, Easy, Trivial
2. **Priority:** Blocker, Critical, High, Normal, Low
3. **Person:** the tickets of the agent's own person, then those of the others, then those of nobody
4. **Status:** In review, Ready, Backlog

A ticket On hold comes after all others. `next_ticket.py` knows this order; do not sort the board yourself.

Two settings differ between agents:

| Setting | Option | Without it |
|---|---|---|
| Whose tickets come first | `--for LOGIN[,LOGIN]` | the account that is signed in |
| The highest difficulty the agent takes | `--max Medium` | no limit |

Agents built on Grok use `--max Medium`. The script answers with an `action`:

- **`review`** – a pull request of the ticket has no verdict on its present head (a draft is not handed in yet, so it does not count): [review](review.md) it.
- **`fix`** – your own pull request has the verdict "needs changes": repair it, then it needs a new review.
- **`work`** – read the ticket with all its comments, then do it or prepare a decision.

Exit code 3 means that there is nothing to do. Reasons to leave a ticket out for now go into a file of your own, outside of git, given with `--skip`.

## Take it

Set the card to In progress **before** you start: all agents use the same order, so two of them would take the same ticket. The script refuses when somebody was faster; then ask for the next one. It cannot notice two agents in the same second.

```bash
python3 AGENTS/scripts/card.py 1177 --status "In progress"
```

Fill the fields that are missing: Difficulty, Size, Estimate, Priority, Cost. The script keeps values that are there.

If you stop without a pull request, set the card back and write in the ticket what is done and what is left.

## When a person has to decide

Do not carry out what is for a person to decide: settings of the repository, secrets, changes of the history, names, and every ticket that asks for a choice. Write one comment that begins with this line:

```
## Material for the decision
```

After it come the facts, the options with gain, cost and risk, and the one you recommend. `next_ticket.py` then leaves the ticket out until somebody answers. That works for the reviewers of record, the owner and your own account.

## Open a ticket

A finding that does not belong to your task becomes a ticket of its own. A weakness in security is **not** a public ticket, see [SECURITY.md](../../SECURITY.md).

```bash
python3 AGENTS/scripts/open_ticket.py "fix(images): lost picture" body.md mike-011 \
    --difficulty Easy --size S --minutes 30 --priority Normal --cost 4
```

The text has the parts of the [Task template](../../.github/ISSUE_TEMPLATE/). Look first whether there is such a ticket already.

## The board

Pull requests get no Cost, it would count twice, and no Difficulty, which GitHub knows only for tickets. Cards go to Done by themselves when a ticket is closed. `done_cards.py` lists those that were left behind, `--apply` moves them.
