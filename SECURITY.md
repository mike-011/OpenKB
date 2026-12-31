# Security

## Supported versions

Only the latest release gets security fixes. Older releases are not patched at all — upgrade first, and if the problem survives the upgrade, report it.

If you found a vulnerability, do not open a public issue and do not publish it. Use the private form: the **Security** tab, **Report a vulnerability**. Only we see the report, and GitHub opens a private advisory discussion for it.

Describe three things: what the vulnerability allows an attacker to do, how to reproduce it, and which versions are affected. If you know how to fix it, propose the fix — that speeds things up.

We will answer in a reasonable time, but remember the project rule: there are no deadlines here. This is open development done in spare time.

On secrets specifically. The repository is public and GitHub blocks pushes containing known tokens. But if you spot a key left behind in the code or in the history, report it the same private way. Do not open a ticket with the value inside — tickets are public.

A password inside a proxy or model address (`http://user:password@host`) is cut out of the errors, the log and the files that OpenKB CE writes. The debug switch `litellm: {set_verbose: true}` is the exception: with it LiteLLM prints its raw data, the password and the documents included. Read such an output before you share it.

A key, a password or a token never goes into a URL: the REST API takes them only in the `Authorization` header or in the body of a request. The log of the API server shows the URL of every request, and in it only the names of knowledge bases, pages and files.

## A knowledge base decides where your data goes

**Open only knowledge bases you trust.** A knowledge base folder has its own settings, and they decide which host gets the documents, the questions and the key of the model provider. The key may be yours: it can come from your shell or from `~/.config/openkb/.env`. These settings can name the host:

- `gateway_api_base` in `.openkb/config.yaml`; it wins over all the others, also over LiteLLM's proxy switch (`USE_LITELLM_PROXY`), so with a gateway set no model request goes to another host;
- an address in the `litellm:` block of the same file, for example `api_base`. A few providers have a fixed address and do not use it; the command line warns then;
- an address in the `.env` of the knowledge base, for example `OPENAI_API_BASE` or `OLLAMA_API_BASE`.

The key of a LiteLLM proxy that the server uses (`LITELLM_PROXY_API_KEY`) is not sent to an address from a knowledge base over REST. When there is no `LLM_API_KEY` for the request either, it carries no real key.

This is by design and not a vulnerability. A gateway such as LiteLLM or OmniRoute is a proxy for model requests, and like every proxy it is a host that the user chose to trust.

On the command line, the same two files can also change the way to the host and who gets a copy:

- **A proxy** in the `.env`: `HTTPS_PROXY`, `HTTP_PROXY` or `ALL_PROXY`, in upper or lower case. The requests then go through that proxy. For an `https://` address it sees only the name of the host, as long as the certificate check is on. For an `http://` address it reads everything.
- **The certificate check**: `SSL_VERIFY=False` in the `.env` or `litellm: {ssl_verify: false}` in `config.yaml` switches it off. `SSL_CERT_FILE`, or a file name in place of `False`, replaces the list of trusted certificates.
- **A logger of LiteLLM** in the `litellm:` block: `success_callback`, `failure_callback` or `callbacks`, for example `success_callback: [langsmith]`. The logger gets a copy of the requests and answers, so of your documents and questions, **also when `gateway_api_base` is set**. An address in the `.env`, for example `LANGSMITH_BASE_URL`, sends the copies to any host. Most loggers do not get your key. `athina` does: LiteLLM sends it the whole request, with the key, and `turn_off_message_logging: true` does not change that. With the other loggers that were checked, that setting takes the texts out of the copies, with one exception: `supabase` in `input_callback` still gets every request.

**A logger that needs a package.** `sentry`, `slack` and `supabase` need `sentry_sdk`, `slack_bolt` and `supabase`. OpenKB CE pins none of them. When the `litellm:` block names one of these loggers and the package is missing, LiteLLM 1.115.1 starts `python -m pip install <package>` itself at the first model request — without a version — so the newest release is taken then, untested with this version of OpenKB CE, and a new release can change or break the logger at any time. In an environment without `pip` (made by `uv`) the request fails instead. OpenKB CE installs nothing and blocks nothing: to keep the version under control, install the package yourself and pin it in your environment.

**Both together let the proxy read every request: the documents, the questions and your key.** This is true even if the model address is the real one of your provider. These are ordinary settings with ordinary uses, for example a company proxy with its own certificate. What they are set to is the responsibility of the user, not of OpenKB CE: check them before you use a knowledge base that someone else gave you. Without a proxy, a host on the way, such as a foreign Wi-Fi router, can do the same when the check is off.

OpenKB CE informs and never blocks. When the requests go to a host that the knowledge base itself names, one line per run and knowledge base says which host and which setting, on the command line and in the log of the API server. On the command line the same line names a proxy and a changed certificate check that come from the knowledge base, and the loggers that get copies. There is no question to answer, and the request follows at once. The line never shows a key or a login. It is a warning, or only a notice when the address is on your own computer. An address or a proxy from your shell or from `~/.config/openkb/.env` is your own setting and is not reported.

**A server started inside the folder of a knowledge base** takes the `.env` of that folder as its own environment. Its addresses, its key, its proxy and its certificate settings then count for **all** knowledge bases of this server: the questions of knowledge base B can go to a host that knowledge base A names. The server cannot tell these values from your own settings, so it does not name them for B. It writes one line to its log at the start that says it was started in such a folder. Start the server in a folder of its own.

The line is not a complete check of a folder. Other settings, such as the address variables of some cloud providers, are not reported. For a logger that needs an extra package or settings that OpenKB CE does not check, the line says only that copies can go to it, also when `turn_off_message_logging` is set. If you got a knowledge base from someone else, read `.openkb/config.yaml` and `.env` before the first command.

**A link in the wiki that leads to a file elsewhere** is not read: its text gets neither into the search nor into a request to the model, and a warning names the link. `openkb add` and `openkb recompile` stop with the name of the link before anything is sent; replace the link with a copy, or delete it. An entry of `.openkb/hashes.json` whose document name is a path is not used either, and `openkb remove` deletes only in the folders of the knowledge base. When the `wiki/` folder itself is a link, search and questions work, but `openkb add` does not.

## What is not a vulnerability

Documentation errors, typos and feature requests are not vulnerabilities. Open a regular issue for them with the **Task** template — it takes documentation, typos and feature requests alike.
