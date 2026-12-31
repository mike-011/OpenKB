# Hand in a pull request

The five things every change needs are in the golden principles, [Change discipline](../../docs/golden-principles.md#change-discipline). This page is about the way there.

1. **Branch** off `dev`, in a worktree of its own, so that several tasks do not get in each other's way.
2. **Test.** Run the whole suite once before the hand-in, `ruff` and `mypy` too, and `scripts/commit_lint.py` for the commit messages ([CONTRIBUTING.md](../../CONTRIBUTING.md#working-locally)). A new test for a fault has to fail without the repair.
3. **Bring `dev` in** with a merge when the branch is behind, and resolve conflicts on the branch. `trial_merge.py` names the conflicts your branch would bring to other open pull requests, `update_branches.py` merges `dev` into your branches. Once there is a review, no rebase and no forced push: the review names a commit.
4. **Write the text** after [the template](../../.github/pull_request_template.md): what changes for the user, the checklist, the evidence. Say what was not checked.
5. **Hand in:**

   ```bash
   git push -u origin fix/12-lost-picture
   python3 AGENTS/scripts/hand_in.py fix/12-lost-picture --title "fix(images): …" --body pr.md
   ```

   This opens the pull request into `dev`, assigns the owner and sets the cards to In review. Which cards: the tickets that the text names with `Fixes #12`, or with `Refs #12` when it closes none. With `--draft` it only opens a draft, for example to let CI run; the same command with nothing but the branch takes it out of draft.
6. **Wait for CI**, then get a [review](review.md). After "needs changes": repair, push, new review.

## Before a batch is merged

Two pull requests can be green alone and break each other's tests. So the one who merges several at once tries them together first, in the order of the merge:

```bash
python3 AGENTS/scripts/integrate.py 12 15 14 --test
```

Then merge the batch and wait for the green CI on `dev`. A pull request that was built on one of the batch gets conflicts by that merge: its author runs `update_branches.py --stacked --push` and asks for a new review.

**No agent pushes to `dev` or `main` or sets a tag** unless the owner gave it that role. Who may merge depends on the class of the change: golden principles, [Who merges](../../docs/golden-principles.md#autonomy-classes). When in doubt, do not.
