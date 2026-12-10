# Feishu

Feishu (Lark) Base automation for the Novogene sales and project dashboards.

`automation/feishu` was copied from kimtk94/Codex at commit ffdc524. Scheduled
automation (the 20-minute repository scheduler, mail, SFDC and CSS jobs) still
runs from kimtk94/Codex; workflows here are started by hand only.

Do not add pricing, customer data or internal manuals to this public repository.

Some copied tests check workflow files and `automation/ops` modules that stay in
kimtk94/Codex, so a full `unittest discover` here reports those as missing.
Each workflow in this repository runs only its own tests.
