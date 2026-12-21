"""The same-body key: equal exactly when two functions differ in nothing a call can observe."""

import pytest

from reweave_engine.normalize import normalize_unit
from reweave_shared import Language

PY, TS, JS = Language.PYTHON, Language.TYPESCRIPT, Language.JAVASCRIPT


def key(text: str, language: Language = TS, *, tsx: bool = False) -> str | None:
    return normalize_unit(text, language, tsx=tsx).body_key


def same(left: str, right: str, language: Language = TS) -> bool:
    left_key, right_key = key(left, language), key(right, language)
    assert left_key is not None
    assert right_key is not None
    return left_key == right_key


OFFSET = """function cellOffset({ value, range }: { value: number; range: [number, number] }) {
  const [low, high] = range;
  return Math.round(((value - low) / (high - low)) * 100);
}"""


class TestWhatTheKeyIgnores:
    def test_the_functions_own_name(self) -> None:
        assert same(OFFSET, OFFSET.replace("cellOffset", "offsetForCell"))

    def test_comments_and_whitespace(self) -> None:
        reflowed = OFFSET.replace(
            "const [low, high] = range;", "// split\n  const [ low,high ]=range;"
        )
        assert same(OFFSET, reflowed)

    def test_typescript_annotations(self) -> None:
        assert same(OFFSET, OFFSET.replace("[number, number]", "ValueRange"))

    def test_return_types_type_parameters_and_type_arguments(self) -> None:
        typed = (
            "function keys<T>(items: T[]): Set<string> {\n"
            "  return new Set<string>(items.map(String));\n}"
        )
        bare = "function keys(items) {\n  return new Set(items.map(String));\n}"
        assert same(typed, bare)

    def test_an_unused_trailing_parameter_in_javascript(self) -> None:
        left = (
            "const ordinal = (n, _options) => {\n"
            "  const number = Number(n);\n  return number + '.';\n};"
        )
        right = "const ordinal = (n) => {\n  const number = Number(n);\n  return number + '.';\n};"
        assert same(left, right, JS)
        assert same(left, right, TS)

    def test_a_typed_unused_trailing_parameter(self) -> None:
        left = "function label(n: number, _locale?: string): string {\n  return `#${n}`;\n}"
        right = "function label(n: number): string {\n  return `#${n}`;\n}"
        assert same(left, right)

    def test_the_binding_around_an_arrow_function(self) -> None:
        bound = "export const double: Fn = (x: number) => {\n  return x * 2;\n};"
        bare = "(x) => {\n  return x * 2;\n}"
        assert same(bound, bare)

    def test_parentheses_around_a_lone_arrow_parameter(self) -> None:
        assert same("x => {\n  return x * 2;\n}", "(x) => {\n  return x * 2;\n}")


class TestWhatTheKeyKeeps:
    @pytest.mark.parametrize(
        ("left", "right", "language"),
        [
            (
                "def percent_change(old, new):\n    return (new - old) / old",
                "def growth_rate(new, old):\n    return (new - old) / old",
                PY,
            ),
            (
                "function lift(lo: number, hi: number, v: number) {\n  return v < lo ? lo : hi;\n}",
                "function lift(v: number, lo: number, hi: number) {\n  return v < lo ? lo : hi;\n}",
                TS,
            ),
        ],
        ids=["python", "typescript"],
    )
    def test_parameter_order(self, left: str, right: str, language: Language) -> None:
        assert not same(left, right, language)

    @pytest.mark.parametrize(
        ("left", "right", "language"),
        [
            (
                "def read(path, keep_blank=False):\n    return load(path, keep_blank)",
                "def read(path, keep_blank=True):\n    return load(path, keep_blank)",
                PY,
            ),
            (
                'function price(n: number, currency = "USD") {\n  return format(n, currency);\n}',
                'function price(n: number, currency = "EUR") {\n  return format(n, currency);\n}',
                TS,
            ),
        ],
        ids=["python", "typescript"],
    )
    def test_default_values(self, left: str, right: str, language: Language) -> None:
        assert not same(left, right, language)

    def test_an_unused_extra_parameter_in_python(self) -> None:
        """Python raises TypeError on a wrong argument count, so the parameter is observable."""
        left = "def on_shutdown(app):\n    app.stop()\n    return True"
        right = "def on_shutdown(app, reason):\n    app.stop()\n    return True"
        assert not same(left, right, PY)

    def test_python_annotations(self) -> None:
        """FastAPI, pydantic and singledispatch read them at run time."""
        left = "def parse(raw: int):\n    return handle(raw)"
        right = "def parse(raw: str):\n    return handle(raw)"
        assert not same(left, right, PY)

    def test_a_trailing_parameter_the_body_uses(self) -> None:
        """Takes `clock` as a parameter where the other reads the module's."""
        left = "function expired(token: Token) {\n  return token.at <= clock.now();\n}"
        right = (
            "function expired(token: Token, clock: Clock) {\n  return token.at <= clock.now();\n}"
        )
        assert not same(left, right)

    def test_unused_parameters_when_the_body_reads_arguments(self) -> None:
        left = "function log(a, b) {\n  return console.log(...arguments);\n}"
        right = "function log(a) {\n  return console.log(...arguments);\n}"
        assert not same(left, right, JS)

    @pytest.mark.parametrize(
        "parameter",
        ["opts = {}", "...rest", "{ verbose }", "[first]"],
        ids=["default", "rest", "object-pattern", "array-pattern"],
    )
    def test_trailing_parameters_that_are_more_than_a_name(self, parameter: str) -> None:
        left = f"function run(task, {parameter}) {{\n  return task();\n}}"
        right = "function run(task) {\n  return task();\n}"
        assert not same(left, right, JS)

    def test_only_trailing_parameters_are_dropped(self) -> None:
        left = "function second(_a, b) {\n  return b;\n}"
        right = "function second(b) {\n  return b;\n}"
        assert not same(left, right, JS)

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ("async function f(x) {\n  return g(x);\n}", "function f(x) {\n  return g(x);\n}"),
            ("function* f(x) {\n  return g(x);\n}", "function f(x) {\n  return g(x);\n}"),
            ("function f(x) {\n  return g(x);\n}", "const f = (x) => {\n  return g(x);\n};"),
        ],
        ids=["async", "generator", "declaration-vs-arrow"],
    )
    def test_how_the_function_is_declared(self, left: str, right: str) -> None:
        assert not same(left, right, JS)

    @pytest.mark.parametrize(
        ("left", "right"),
        [
            ('def f(x):\n    return x + ""', 'def f(x):\n    return x + " "'),
            ("def f(x):\n    return x + 1", "def f(x):\n    return x + 2"),
            ("def f(x):\n    return x < 1", "def f(x):\n    return x <= 1"),
            ("def f(x):\n    return x.a", "def f(x):\n    return x.b"),
        ],
        ids=["whitespace-in-a-string", "number", "operator", "attribute"],
    )
    def test_literals_operators_and_names_inside_the_body(self, left: str, right: str) -> None:
        assert not same(left, right, PY)


class TestNoKey:
    """A missing key costs recall, never precision."""

    @pytest.mark.parametrize(
        ("text", "language"),
        [
            ("function a(x) {\n  return x;\n}\nfunction b(x) {\n  return x;\n}", JS),
            ("render(a) {\n  return items.map((x) => x + a);\n}", JS),
            ("render(a: number) {\n  return a;\n}", TS),
            ("function broken(x) {\n  return x +;\n}", JS),
            ("@cache\ndef f(x):\n    return x", PY),
            ("const a = 1;", TS),
        ],
        ids=[
            "two-functions",
            "method-cut-from-its-class",
            "typed-method-cut-from-its-class",
            "parse-error",
            "decorated",
            "not-a-function",
        ],
    )
    def test_anything_but_one_clean_function(self, text: str, language: Language) -> None:
        assert key(text, language) is None

    def test_a_nested_callback_never_stands_in_for_the_unit(self) -> None:
        """Two methods sharing only `(x) => x + 1` must not share a key through it."""
        assert key("load(a) {\n  return a.map((x) => x + 1);\n}", JS) is None

    def test_tsx_components_get_a_key(self) -> None:
        component = "function Badge({ n }: { n: number }) {\n  return <b>{n}</b>;\n}"
        assert key(component, TS, tsx=True) is not None
