"""The test files that read documentation (#1018).

Each of them opens a document that ``scripts/ci_changes.py`` treats as
documentation. ``conftest.py`` gives them the marker ``docs``, and CI runs only
them when a pull request changes nothing but documentation. A new test that
reads such a document goes on this list. A forgotten one still runs on the push
to ``dev``, where the whole suite always runs.
"""

READS_DOCUMENTS = {
    "contract/test_pageindex_page_limit.py",
    "test_agents_md_module_map.py",
    "test_agents_scripts.py",
    "test_ci_changes.py",
    "test_cloud_page_gaps.py",
    "test_codeowners.py",
    "test_dependency_policy.py",
    "test_docs_config_reference.py",
    "test_docs_english.py",
    "test_docs_gitignore.py",
    "test_docs_hygiene.py",
    "test_docs_install_commands.py",
    "test_docs_match_code.py",
    "test_docs_workflow.py",
    "test_e2e_doc_claims.py",
    "test_env_advice.py",
    "test_estimate.py",
    "test_example_configs.py",
    "test_hidden_characters.py",
    "test_init_piped_key.py",
    "test_lan_pool.py",
    "test_leaderboard.py",
    "test_message_lint.py",  # the title and the commits of the pull request
    "test_onedrive.py",
    "test_privacy_policy.py",
    "test_python_support.py",
    "test_bench_report_add_status.py",
    "test_recount_tables.py",
    "test_repo_docs.py",
    "test_sdist_contents.py",  # a new document has to be in the archive
    "test_security_policy.py",
}
