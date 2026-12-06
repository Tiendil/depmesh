import pytest

from depmesh.discovery import errors
from depmesh.discovery.artifacts import CaptureName, TemplateText


class TestTemplateText:
    def test_variables__extracts_regular_and_optional_references(self) -> None:
        template = TemplateText("@/{package?}/{**subpath}/{*name}/test_{module}.py")

        assert template.variables == {CaptureName("package"), CaptureName("module")}

    @pytest.mark.parametrize(
        ("template", "captures", "expected"),
        [
            ("@/src/{package?}/{module}.py", {"package": "", "module": "api"}, "@/src//api.py"),
            ("@/src/{package?}/{module}.py", {"package": "a/b", "module": "api"}, "@/src/a/b/api.py"),
            ("{first?}/{second?}/file", {"first": "", "second": ""}, "//file"),
            ("{package?}/file", {"package": ""}, "/file"),
            ("a/{package?}", {"package": ""}, "a/"),
            ("@/{package?}", {"package": ""}, "@/"),
            ("{package?}", {"package": ""}, ""),
            ("test_{module?}.py", {"module": ""}, "test_.py"),
            ("--module={module?}", {"module": ""}, "--module="),
            ("^prefix{suffix?}[0-9]{2}$", {"suffix": ""}, "^prefix[0-9]{2}$"),
            ("{name}", {"name": " "}, " "),
            ("@/{package?}/test_{module}.py", {"package": "{module}", "module": "api"}, "@/{module}/test_api.py"),
            ("@//src//{module}.py", {"module": "api"}, "@//src//api.py"),
            ("literal text", {}, "literal text"),
        ],
    )
    def test_substitute__expands_text_without_rewriting_separators(
        self, template: str, captures: dict[str, str], expected: str
    ) -> None:
        assert TemplateText(template).substitute(captures).unwrap() == expected

    def test_substitute__reports_each_empty_required_capture_once(self) -> None:
        template = TemplateText("{second}/{allowed?}/{first}/{second}/{first?}")

        failures = template.substitute({"first": "", "second": "", "allowed": ""}).unwrap_err()

        assert failures == [
            errors.EmptyRequiredCapture(capture="first", template=template.value),
            errors.EmptyRequiredCapture(capture="second", template=template.value),
        ]

    @pytest.mark.parametrize("template", ["{package}", "{package?}"])
    def test_substitute__requires_declared_capture(self, template: str) -> None:
        with pytest.raises(KeyError, match="package"):
            TemplateText(template).substitute({})
