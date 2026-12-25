# OpenKB CE by sysadmins — Privacy Policy

OpenKB CE by sysadmins ("OpenKB CE") is open-source software that runs on your own computer or server. The OpenKB CE project does not run a service, has no servers that receive your data, and collects no analytics or telemetry.

## Google Drive and Microsoft OneDrive

If you connect a Google Drive folder or a OneDrive path, OpenKB CE:

- asks only for read-only access (`https://www.googleapis.com/auth/drive.readonly` for Google Drive);
- lists and downloads files only from the folder or path you bind;
- stores the OAuth refresh token only on your machine, in `<kb>/.env` with file mode `0600`;
- never modifies, deletes, or shares your files;
- never sends your files, file names, or tokens to the OpenKB CE maintainers.

Downloaded files are compiled into your local wiki. To compile them, OpenKB CE sends their text to the language model provider that **you** configure (for example OpenAI, Anthropic, or a local Ollama). That provider's own privacy policy applies to that data.

OpenKB CE's use and transfer of information received from Google APIs adheres to the [Google API Services User Data Policy](https://developers.google.com/terms/api-services-user-data-policy), including the Limited Use requirements.

## Amazon S3 and S3-compatible storage

Access keys are read from your environment or `<kb>/.env` and stay on your machine.

## Revoking access

Remove the binding with `openkb source remove <name>` and delete the token from `<kb>/.env`. For Google, you can also revoke access at <https://myaccount.google.com/permissions>.

## Contact

Open an issue at <https://github.com/mike-011/OpenKB/issues>.
