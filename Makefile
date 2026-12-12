PYTHON ?= python3
MCP_PYTHON ?= .venv/bin/python
SAMPLE = --record examples/records.json --portfolio examples/holdings.csv

.PHONY: test demo pick test-mcp mcp-config
test:
	$(PYTHON) -m unittest discover -s tests -v

demo:
	$(PYTHON) whoxy-company.py example.test --record examples/registration.json --portfolio examples/holdings.csv

pick:
	$(PYTHON) whoxy-company.py -i --offline $(SAMPLE)

test-mcp:
	$(MCP_PYTHON) -m unittest discover -s tests_mcp -v

mcp-config:
	@$(MCP_PYTHON) whoxy_mcp.py --print-config $(SAMPLE)
