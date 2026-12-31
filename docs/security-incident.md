# When something looks like an attack

For the owner and for every agent that works on OpenKB CE. A false alarm costs an hour,
so start at the first real suspicion: a key in a commit or a log, a commit, tag, workflow
run or collaborator that nobody knows, a release that nobody made.

**An agent stops its work, tells the owner and changes nothing.** It names the place, for
example "a key in the log of run 123", never the value. The steps below are the owner's.

## The first ten minutes

1. **Is it your own account?** Then first change its password, end all other sessions
   (Settings → Sessions) and remove the SSH keys and authorized apps that you do not know.
   A new key is useless while a stranger still reads along.
2. **Stop what could run.** Open the *Actions* tab and cancel each run that is still in
   progress. Then Settings → Actions → General → *Disable actions*.
3. **Make the keys worthless.** Deleting a key from the repository does not help. Revoke it
   where it was issued, then make a new one:
   - GitHub tokens: Settings → Developer settings → Personal access tokens;
   - the secrets of the repository: Settings → Secrets and variables → Actions shows the
     names. Revoke each at its service: Telegram (`/revoke` at @BotFather), Cloudflare R2,
     the token for the project board.
4. **Close the door.** Settings → Collaborators: remove the account that did it. You can
   invite it again later. Look at Settings → Deploy keys and Webhooks too.
5. **A bad release:** first download its files, you need them as evidence. Then delete the
   whole release: its files cannot be deleted one by one, because a published release is
   locked. Write down the commit of the tag and delete the tag too: the README also installs
   from the tag and from `main`. So `main` gives out the bad code until step 7 is done: when
   you know the bad commit, do step 7 before step 6. The number cannot be used again; the repaired version gets the next one.

## Then

6. **Find out what happened.** The *Activity* page of the repository shows every push, forced
   ones too. Your [security log](https://github.com/settings/security-log) shows tokens,
   keys and settings. Read also the list of workflow runs and the merged pull requests of the
   last days.
7. **Take the change back** with a revert pull request. Do not rewrite the history: it is the
   evidence, and copies of it exist anyway. While Actions are off no check runs, and a pull
   request waits for them. So open the protection of `dev` and `main` for this one change, as
   for a release (`CONTRIBUTING.md`, "Release and hotfix"), and close it again.
8. **Look at what the change could reach**: machines where it ran, and keys that were there.
9. **Switch Actions on again** when the keys are new and the revert is on `dev` and `main`.
10. **Tell the users** when a released version was affected: a GitHub security advisory with
   the versions, what the code did and what to do now.
11. **Write a ticket** with the times, the cause and the check that would have caught it. Not
    before the hole is closed: tickets are public.
