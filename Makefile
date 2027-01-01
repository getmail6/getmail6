# docs/COPYING 2a + DRY: https://github.com/getmail6/getmail6
# Please refer to the git history regarding who changed what and when in this file.

# Needs Docker Daemon running
# systemctl start docker

.PHONY: doc
doc:
	links -dump docs/documentation.html > docs/documentation.txt
	links -dump docs/configuration.html > docs/configuration.txt
	links -dump docs/faq.html > docs/faq.txt
	links -dump docs/troubleshooting.html > docs/troubleshooting.txt

.PHONY: dockertest
dockertest:
	(cd test && source ./prepare.sh && restart_dms && d_docker "bats getmaildms.bats") || true

.PHONY: fortest
fortest:
	pip install -r requirements-dev.txt
	pip install -e .

.PHONY: unittests
unittests: fortest
	pytest

.PHONY: venvtest
venvtest:
	uv venv --python 3.14.7 --clear; \
	source ./.venv/bin/activate; \
	uv pip install -r requirements-dev.txt; \
	./.venv/bin/python -m pip install -e .; \
	./.venv/bin/python -m pytest

.PHONY: test
test: unittests dockertest
	(cd test && docker compose down) || true

.PHONY: codespell
codespell:
	codespell

.PHONY: lint
lint:
	ruff check .
	ruff check getmail
	ruff check getmail-gmail-xoauth-tokens
	ruff check getmail_fetch
	ruff check getmail_maildir
	ruff check getmail_mbox

.PHONY: tox
tox:
	uvx --with tox-uv tox -p auto

.PHONY: check
check: codespell lint tox
	/usr/bin/man -l docs/getmail.1
	/usr/bin/man -l docs/getmails.1
	/usr/bin/man -l docs/getmail_fetch.1
	/usr/bin/man -l docs/getmail_maildir.1
	/usr/bin/man -l docs/getmail_mbox.1
	restview --long-description --strict

.PHONY: dist
dist: doc
	python -m build

.PHONY: docrepo
docrepo: # update https://github.com/getmail6/getmail6.github.io
	(cd ../getmail6.github.io && git pull) || true
	yes | cp docs/*.html ../getmail6.github.io || true
	yes | cp docs/getmailrc-examples ../getmail6.github.io || true
	(cd ../getmail6.github.io && V=$$(../getmail6/getmail --version | cut -d' ' -f 2) git commit -am "v$$V") || true
	(cd ../getmail6.github.io && git push) || true

# ./pypi.sh to upload to PYPI no more needed due to
# .github/workflows/publish.yml
# .github/workflows/publish6.yml
.PHONY: up6
up6: dist
	twine upload --verbose `ls dist/*whl -rt | tail -1` `ls dist/*.tar.gz -rt | tail -1` -u__token__ -p`pass show pypi.org/getmail6_api_token`

.PHONY: up
up: dist
	twine upload --verbose `ls dist/*.whl -rt | tail -1` `ls dist/*.tar.gz -rt | tail -1` -u__token__ -p`pass show pypi.org/getmail_api_token`

# "make doc" and commit all changes then run "make tag". Then, to make the release go to
# https://github.com/getmail6/getmail6
.PHONY: tag
tag: dist docrepo
	echo v$$(./getmail --version | cut -d ' ' -f 2)
	git commit -am v$$(./getmail --version | cut -d ' ' -f 2) || true
	git push || true
	git tag -s v$$(./getmail --version | cut -d ' ' -f 2) -m v$$(./getmail --version | cut -d ' ' -f 2)
	git verify-tag v$$(./getmail --version | cut -d ' ' -f 2)
	git push origin v$$(./getmail --version | cut -d ' ' -f 2) --follow-tags

.PHONY: cleandocker
cleandocker:
	docker network prune
	docker rm -vf $$(docker ps -aq)
	docker rmi -f $$(docker images -aq)

.PHONY: log
log:
	cd test && docker compose logs

