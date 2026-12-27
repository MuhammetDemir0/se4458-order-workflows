"""The layering is checked by the build: handler -> service -> port <- repository.

* A handler only validates input, wires the service and converts the result.
* A service holds the business rules and knows no AWS SDK and no repository class.
* Only orderlib.repositories (and the client factory orderlib.aws) use boto3.
"""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
FUNCTIONS = sorted(p for p in (SRC / "functions").iterdir() if p.is_dir())
HANDLERS = [d / f"{d.name}.py" for d in FUNCTIONS]
BUSINESS = sorted(p for d in FUNCTIONS for p in d.glob("*.py") if p.stem != d.name)
ORDERLIB = SRC / "layer" / "python" / "orderlib"
AWS_SDK = ("boto3", "botocore")


def imports(path):
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            found |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    return found


def uses(path, *modules):
    return {i for i in imports(path) if any(i == m or i.startswith(m + ".") for m in modules)}


@pytest.mark.parametrize("handler", HANDLERS, ids=lambda p: p.stem)
def test_handler_has_no_data_access_and_delegates_to_a_service(handler):
    assert not uses(handler, *AWS_SDK, "orderlib.aws")
    tree = ast.parse(handler.read_text(encoding="utf-8"))
    functions = [n.name for n in tree.body if isinstance(n, ast.FunctionDef)]
    assert functions == ["handler"], "helpers and rules belong into the service"
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "service"]
    assert calls, "the handler must call its service"


@pytest.mark.parametrize("module", BUSINESS, ids=lambda p: p.stem)
def test_business_code_is_independent_of_aws(module):
    assert not uses(module, *AWS_SDK, "orderlib.aws", "orderlib.repositories")


def test_every_function_has_a_service():
    assert len(FUNCTIONS) == 10
    for directory in FUNCTIONS:
        assert list(directory.glob("*_service.py")), f"{directory.name} has no service"


def test_only_repositories_use_the_aws_sdk():
    for path in ORDERLIB.rglob("*.py"):
        if path.parent.name != "repositories" and path.name != "aws.py":
            assert not uses(path, *AWS_SDK, "orderlib.aws"), path.name
