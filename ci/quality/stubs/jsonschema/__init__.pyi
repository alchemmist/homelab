from collections.abc import Iterable, Mapping, Sequence

class ValidationError(Exception):
    absolute_path: Sequence[object]
    validator: object
    validator_value: object
    instance: object
    message: str

class SchemaError(ValidationError): ...

class _Draft202012Validator:
    def __init__(
        self, schema: Mapping[str, object] | bool, *args: object, **kwargs: object
    ) -> None: ...
    def iter_errors(
        self, instance: object, *args: object, **kwargs: object
    ) -> Iterable[ValidationError]: ...
    def validate(self, instance: object, *args: object, **kwargs: object) -> None: ...

Draft202012Validator = _Draft202012Validator
