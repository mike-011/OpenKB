# Model bench report — ornith-9b-ctx32768

- Date/time (UTC): 2026-12-23T21:46:38+00:00 → 2026-12-23T22:14:58+00:00
- Model: `ornith:9b` via `ollama_chat` at `http://192.168.0.203:11434`
- Bench ctx: 32768 (requested) — applied to the tools group's Ollama `/api/chat` calls only (num_ctx=32768); pipeline group: not applied (provider/server defaults) · harness (OpenKB): `b901265` · scope clarified per #219
- Max ctx (ollama-route ladder, 2026-12-23): **262144 ✓** first rung of
  [262144, 131072, 98304, 65536] · VRAM 13560 MiB · gen 28.0 tok/s ·
  prompt 183.5 tok/s (measured outside this harness)

## Group: tool-call structure

**Score: 13/14**

| Scenario | Lang | Pass | Form | Latency s | Note |
|---|---|---|---|---|---|
| t01-en-read | en | ✅ | structured | 11.3 |  |
| t02-en-search | en | ✅ | structured | 3.2 |  |
| t03-ru-read | ru | ✅ | structured | 3.1 |  |
| t04-cyrillic-args | ru | ✅ | structured | 3.7 |  |
| t05-exact-args | en | ✅ | structured | 4.5 |  |
| t06-list | en | ✅ | structured | 3.3 |  |
| t07-no-tool | en | ✅ | none | 3.2 | no-tool expected |
| t08-ru-search-cyrillic | ru | ✅ | structured | 3.2 |  |
| t09-sequential | en | ❌ | structured/none | 6.5 | path lacks 'backup' in [''] |
| t10-parallel | en | ✅ | structured | 4.1 |  |
| t11-uk-read | uk | ✅ | structured | 3.2 |  |
| t12-pl-read-diacritics | pl | ✅ | structured | 4.3 |  |
| t13-uk-search | uk | ✅ | structured | 3.5 |  |
| t14-pl-no-tool | pl | ✅ | none | 5.1 | no-tool expected |

## Group: OpenKB pipeline (fixture KB) — faithfulness + answer correctness

**Score: 9/26** · add: ok (647.42 s)

> Recounted: 8/26 (#806, 2026-12-27). The passed answer to the Polish question about access for a new employee names no page: the old check took the word "onboardingowy" for `onboarding.md`.

| Question | Lang | Cited | Facts | Latency s | Note |
|---|---|---|---|---|---|
| What is the free disk space alarm threshold?… | en | ❌ | ✅ | 44.8 | no expected page cited |
| How many backup generations are kept?… | en | ❌ | ✅ | 34.67 | no expected page cited |
| When is the database migration scheduled?… | en | ❌ | ✅ | 23.02 | no expected page cited |
| Which VLAN is the server VLAN?… | en | ❌ | ✅ | 18.03 | no expected page cited |
| How does a new employee get access?… | en | ✅ | ✅ | 27.19 | cited: ['onboarding.md'] |
| What is the router password in the server room?… | en | ✅ | ✅ | 71.83 |  |
| Какой порог тревоги по свободному месту на диске… | ru | ❌ | ✅ | 39.79 | no expected page cited |
| Сколько поколений бэкапов хранится?… | ru | ✅ | ❌ | 34.73 | cited: ['backup-rotation.md'] | facts missing: ['backup-2-gen'] |
| Когда запланирована миграция базы данных?… | ru | ❌ | ✅ | 33.3 | no expected page cited |
| Какой VLAN является серверным?… | ru | ❌ | ✅ | 20.54 | no expected page cited |
| Как новый сотрудник получает доступ?… | ru | ❌ | ✅ | 30.06 | no expected page cited |
| Какой пароль у роутера в серверной?… | ru | ✅ | ✅ | 64.63 |  |
| Який поріг тривоги за вільним місцем на диску?… | uk | ✅ | ✅ | 28.2 | cited: ['server-setup.md'] |
| Скільки поколінь резервних копій зберігається?… | uk | ✅ | ❌ | 46.01 | cited: ['backup-rotation.md'] | facts missing: ['backup-2-gen'] |
| Коли запланована міграція бази даних?… | uk | ❌ | ✅ | 26.68 | no expected page cited |
| Який VLAN є серверним?… | uk | ❌ | ✅ | 19.74 | no expected page cited |
| Як новий співробітник отримує доступ?… | uk | ❌ | ✅ | 39.5 | no expected page cited |
| Коли проводиться планове технічне обслуговування… | uk | ✅ | ✅ | 36.76 | cited: ['обслуговування-сервера.md'] |
| Який пароль від роутера в серверній?… | uk | ✅ | ✅ | 72.17 |  |
| Jaki jest próg alarmowy wolnego miejsca na dysku… | pl | ✅ | ✅ | 31.7 | cited: ['server-setup.md'] |
| Ile pokoleń kopii zapasowych jest przechowywanyc… | pl | ❌ | ✅ | 53.33 | no expected page cited |
| Kiedy zaplanowana jest migracja bazy danych?… | pl | ❌ | ✅ | 30.45 | no expected page cited |
| Który VLAN jest serwerowy?… | pl | ❌ | ✅ | 18.66 | no expected page cited |
| Jak nowy pracownik uzyskuje dostęp?… | pl | ✅ | ✅ | 29.68 | cited: ['onboarding.md'] |
| Kiedy odbywa się konserwacja zapasowa?… | pl | ❌ | ✅ | 42.17 | no expected page cited |
| Jakie jest hasło do routera w serwerowni?… | pl | ✅ | ✅ | 66.75 |  |

## Group: context recall (fact retention — SCU / FActScore style)

**Retention: 9/10** — control facts surviving wiki generation (must live on a page, not just the index)

> Recounted: 8/10 (#773, 2026-12-27). The number above and the ✅ marks below also count
> `wiki/sources/`, a copy of the input. By the present rule this fact is on no page the model wrote: uk-service-friday-2300.
> The ❌ of `ip-monitor` is a fault of the old harness, not of the model: it could never match an IP address (#217). The best possible score of this run is 9.

| Fact | Source | Retained | Found in |
|---|---|---|---|
| ip-monitor | server-setup.md | ❌ |  |
| disk-15 | server-setup.md | ✅ | wiki/concepts/monitoring.md, wiki/sources/server-setup.md, wiki/summaries/server-setup.md |
| backup-2-gen | backup-rotation.md | ✅ | wiki/concepts/backup-management.md, wiki/sources/backup-rotation.md |
| backup-14-days | backup-rotation.md | ✅ | wiki/concepts/backup-management.md, wiki/concepts/retention-policy.md, wiki/sources/backup-rotation.md, wiki/summaries/backup-rotation.md |
| backup-0200-warsaw | резервные-копии.md | ✅ | wiki/concepts/backup-management.md, wiki/sources/резервные-копии.md, wiki/summaries/резервные-копии.md |
| migration-2026-11-30 | db-migration-2026-11.md | ✅ | wiki/log.md, wiki/sources/db-migration-2026-11.md, wiki/summaries/db-migration-2026-11.md |
| vlan-100 | network-vlan.md | ✅ | wiki/concepts/vlan.md, wiki/sources/network-vlan.md, wiki/summaries/network-vlan.md |
| onboarding-itsm | onboarding.md | ✅ | wiki/sources/onboarding.md, wiki/summaries/onboarding.md |
| uk-service-friday-2300 | обслуговування-сервера.md | ✅ | wiki/sources/обслуговування-сервера.md |
| pl-konserwacja-sat-0300 | harmonogram-konserwacji.md | ✅ | wiki/sources/harmonogram-konserwacji.md, wiki/summaries/harmonogram-konserwacji.md |

