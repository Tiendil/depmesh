import pydantic
import pytest

from depmesh.processing.entities import ProcessingLimits


class TestProcessingLimits:
    @pytest.mark.parametrize("name", ["at_most", "max_dispatches"])
    @pytest.mark.parametrize("value", [0, -1])
    def test_model_validate__requires_positive_bounds(self, name: str, value: int) -> None:
        limits = {"at_most": None, "max_dispatches": None, "frontier": False, name: value}

        with pytest.raises(pydantic.ValidationError) as caught:
            ProcessingLimits.model_validate(limits)

        (error,) = caught.value.errors()
        assert error["loc"] == (name,)
