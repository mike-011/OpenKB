# Security

## Supported versions

Only the latest release gets security fixes. Older releases are not patched at all — upgrade first, and if the problem survives the upgrade, report it.

If you found a vulnerability, do not open a public issue and do not publish it. Use the private form: the **Security** tab, **Report a vulnerability**. Only we see the report, and GitHub opens a private advisory discussion for it.

Describe three things: what the vulnerability allows an attacker to do, how to reproduce it, and which versions are affected. If you know how to fix it, propose the fix — that speeds things up.

We will answer in a reasonable time, but remember the project rule: there are no deadlines here. This is open development done in spare time.

On secrets specifically. The repository is public and GitHub blocks pushes containing known tokens. But if you spot a key left behind in the code or in the history, report it the same private way. Do not open a ticket with the value inside — tickets are public.

A password inside a proxy or model address (`http://user:password@host`) is cut out of the errors, the log and the files that OpenKB CE writes. The debug switch `litellm: {set_verbose: true}` is the exception: with it LiteLLM prints its raw data, the password and the documents included. Read such an output before you share it.

## A knowledge base decides where your data goes

**Open only knowledge bases you trust.** A knowledge base folder has its own settings, and they decide which host gets the documents, the questions and the key of the model provider. The key may be yours: it can come from your shell or from `~/.config/openkb/.env`. These settings can name the host:

- `gateway_api_base` in `.openkb/config.yaml`;
- an address in the `litellm:` block of the same file, for example `api_base` (command line only, the API server does not use it);
- an address in the `.env` of the knowledge base, for example `OPENAI_API_BASE` or `OLLAMA_API_BASE`.

This is by design and not a vulnerability. A gateway such as LiteLLM or OmniRoute is a proxy for model requests, and like every proxy it is a host that the user chose to trust.

OpenKB CE informs and never blocks. When the requests go to a host that the knowledge base itself names, one warning per run and knowledge base says which host and which setting, on the command line and in the log of the API server. There is no question to answer, and the request follows at once. The warning never shows a key or a login. An address from your shell, from `~/.config/openkb/.env` or from the environment of the server is your own setting and is not reported.

The warning is not a complete check of a folder. Other lines of a `.env`, such as `HTTPS_PROXY`, also change the way of the requests on the command line and are not reported. If you got a knowledge base from someone else, read `.openkb/config.yaml` and `.env` before the first command.

## What is not a vulnerability

Documentation errors, typos and feature requests are not vulnerabilities. Open a regular issue for them with the **Task** template — it takes documentation, typos and feature requests alike.
