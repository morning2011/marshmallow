"""Empirical probe for computed-field binding analysis (task 155).

Runs against the repo's own src/ marshmallow via the .venv.
Each section prints OBSERVED behavior; the report cites these runs.
"""
from __future__ import annotations

import warnings
from types import SimpleNamespace

warnings.simplefilter("ignore", DeprecationWarning)

from marshmallow import Schema, fields, ValidationError, missing  # noqa: E402

PASS = []


def section(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def show(label, value):
    print(f"  {label}: {value!r}")


def run(label, fn):
    try:
        result = fn()
        print(f"  [ok] {label} -> {result!r}")
        return result
    except Exception as exc:  # noqa: BLE001
        print(f"  [RAISES {type(exc).__name__}] {label}: {exc}")
        return None


class Obj:
    def __init__(self, name, **kw):
        self.name = name
        self.__dict__.update(kw)

    def __repr__(self):
        return f"Obj(name={self.name!r})"


# ---------------------------------------------------------------------------
section("P1. Binding target captured at Schema construction (Method)")
# ---------------------------------------------------------------------------
calls = []


class MethodSchema(Schema):
    calc = fields.Method("calc_value")

    def calc_value(self, obj):
        calls.append(("method", id(self), id(obj), getattr(obj, "name", "<no-name>")))
        return f"calc:{getattr(obj, 'name', obj)}@schema{id(self) % 100000}"


s1 = MethodSchema()
f = s1.fields["calc"]
show("field class", type(f).__name__)
show("f.parent is s1", f.parent is s1)
show("f.root is s1", f.root is s1)
show("f.name", f.name)
show("captured target __self__ is s1", f._serialize_method.__self__ is s1)
show("captured target func", f._serialize_method.__func__.__qualname__)
show("class _declared_fields holds SAME object as bound f?",
     MethodSchema._declared_fields["calc"] is f)
show("class-level declared field parent", MethodSchema._declared_fields["calc"].parent)
show("s1.declared_fields['calc'] is s1.fields['calc']",
     s1.declared_fields["calc"] is s1.fields["calc"])

o = Obj("Alpha")
out = s1.dump(o)
show("dump(single Obj)", out)
show("recorded call", calls[-1])
show("output embeds schema id match", out["calc"].endswith(f"schema{id(s1) % 100000}"))

# Function field stores the raw callable; no schema-method lookup
fn_calls = []


def plain_fn(obj):
    fn_calls.append((id(obj), getattr(obj, "name", "?")))
    return f"fn:{getattr(obj, 'name', obj)}"


class FuncSchema(Schema):
    calc = fields.Function(plain_fn)


sf = FuncSchema()
ff = sf.fields["calc"]
show("Function.serialize_func is plain_fn", ff.serialize_func is plain_fn)
show("Function parent is sf", ff.parent is sf)
show("FuncSchema dump", sf.dump(Obj("Beta")))
show("fn recorded", fn_calls[-1])

# ---------------------------------------------------------------------------
section("P2. Per-instance field copies and sticky parent")
# ---------------------------------------------------------------------------
# Name collision: field and its target method share the class-attr name.
class CollisionSchema(Schema):
    echo = fields.Method("echo")

    def echo(self, obj):
        return "method-body"


show("CollisionSchema.fields keys", list(CollisionSchema().fields.keys()))
show("CollisionSchema._declared_fields keys",
     list(CollisionSchema._declared_fields.keys()))
show("getattr(CollisionSchema, 'echo') is function?",
     inspect_isfunction := callable(getattr(CollisionSchema, "echo", None)))
run("CollisionSchema().dump(Obj('x'))", lambda: CollisionSchema().dump(Obj("x")))

sa = MethodSchema()
sb = MethodSchema()
fa, fb = sa.fields["calc"], sb.fields["calc"]
show("sa.fields is not sb.fields (dict)", sa.fields is not sb.fields)
show("field objects distinct", fa is not fb)
show("fa target self is sa", fa._serialize_method.__self__ is sa)
show("fb target self is sb", fb._serialize_method.__self__ is sb)
show("class declared field untouched by instantiation",
     MethodSchema._declared_fields["calc"]._serialize_method is None)

# ---------------------------------------------------------------------------
section("P3. Batch input: many=True changes the object shape handed to fields")
# ---------------------------------------------------------------------------
batch_calls = []


def batch_fn(obj):
    batch_calls.append(("fn", type(obj).__name__, id(obj), getattr(obj, "name", None)))
    return "f"


class BatchSchema(Schema):
    tag = fields.Method("tag_method")
    fn_tag = fields.Function(batch_fn)

    def tag_method(self, obj):
        batch_calls.append(("method", type(obj).__name__, id(obj),
                            getattr(obj, "name", None)))
        return getattr(obj, "name", f"RAW({obj!r})")


o1, o2 = Obj("One"), Obj("Two")
id1, id2 = id(o1), id(o2)
res = BatchSchema().dump([o1, o2], many=True)
show("dump([o1,o2], many=True)", res)
show("call sequence", batch_calls)
show("method saw element identities",
     [c[2] for c in batch_calls if c[0] == "method"] == [id1, id2])

# default many from constructor / Meta
smany = BatchSchema(many=True)
show("Schema(many=True).dump([...])", smany.dump([Obj("C"), Obj("D")]))

# tuple and generator are accepted collections
show("tuple input", BatchSchema().dump((Obj("T1"),), many=True))
gen = (Obj(f"G{i}") for i in range(2))
show("generator input", BatchSchema().dump(gen, many=True))

# empty collection
show("empty list", BatchSchema().dump([], many=True))

# None with many=True: implementation falls through to per-object path with obj=None
none_calls = []


class NoneAware(Schema):
    tag = fields.Method("get_tag")

    def get_tag(self, obj):
        none_calls.append(obj)
        return "NONE-OBJ" if obj is None else getattr(obj, "name", "?")


r_none_many = run("dump(None, many=True)", lambda: NoneAware().dump(None, many=True))
show("Method received None? (many)", bool(none_calls) and none_calls[-1] is None)
r_none_single = run("dump(None) single", lambda: NoneAware().dump(None))
show("Method received None (single)?", bool(none_calls) and none_calls[-1] is None)

# many=True against a non-iterable single object -> TypeError from list comp
run("dump(Obj('x'), many=True) (Obj not iterable)",
    lambda: BatchSchema().dump(Obj("Solo"), many=True))

# ---------------------------------------------------------------------------
section("P4. Batch deserialization: what computed deserialize callables receive")
# ---------------------------------------------------------------------------
deser_calls = []
ctx_seen = []


class DeserSchema(Schema):
    name = fields.Str()
    doubled = fields.Method("dump_doubled", deserialize="load_upper")
    ctxfn = fields.Function(
        serialize=lambda o: "s",
        deserialize=lambda val, ctx: ctx_seen.append(dict(ctx)) or f"CTX({val})",
    )

    def dump_doubled(self, obj):
        return obj.name * 2

    def load_upper(self, value):
        deser_calls.append(("method-deser", repr(value), type(value).__name__))
        return value.upper()


ds = DeserSchema(context={"k": "v"}) if False else None  # context kwarg warns; use attr
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    ds = DeserSchema(context={"k": "v"})

show("single load", ds.load({"name": "a", "doubled": "x", "ctxfn": "q"}))
show("Method deserialize received (value only, no row dict)", deser_calls[-1])
show("Function 2-arg deserialize received context", ctx_seen[-1])

rows = [
    {"name": "a", "doubled": "x", "ctxfn": "q1"},
    {"name": "b", "doubled": "y", "ctxfn": "q2"},
]
deser_calls.clear()
ctx_seen.clear()
res = ds.load(rows, many=True)
show("load(rows, many=True)", res)
show("method deser call order/values", deser_calls)
show("ctx seen per row", ctx_seen)

# missing computed key: skipped, no call, no error (no required/default)
deser_calls.clear()
show("load row missing 'doubled'", DeserSchema().load({"name": "a"}))
show("method called for missing key?", bool(deser_calls))

# required computed field missing -> ValidationError via error store
class RequiredCalc(Schema):
    calc = fields.Method("c", deserialize="d", required=True)

    def c(self, obj):
        return 1

    def d(self, v):
        return v


run("load missing required Method", lambda: RequiredCalc().load({}))

# bad row type inside batch -> indexed error; computed field of bad row not run
class Simple(Schema):
    name = fields.Str()


try:
    Simple().load(["ok", 42, {"name": "fine"}], many=True)
except ValidationError as e:
    show("batch with bad row messages", e.messages)
    show("valid_data", e.valid_data)

# non-collection with many=True
try:
    Simple().load({"name": "x"}, many=True)
except ValidationError as e:
    show("load(dict, many=True) messages", e.messages)
    show("valid_data", e.valid_data)

# ---------------------------------------------------------------------------
section("P5. Output-only configuration (serialize only => dump_only)")
# ---------------------------------------------------------------------------
class OutOnly(Schema):
    name = fields.Str()
    calc = fields.Method("calc_value")
    fn = fields.Function(lambda obj: obj.name + "!")

    def calc_value(self, obj):
        return obj.name.upper()


oo = OutOnly()
show("calc.dump_only/load_only", (oo.fields["calc"].dump_only, oo.fields["calc"].load_only))
show("fn.dump_only/load_only", (oo.fields["fn"].dump_only, oo.fields["fn"].load_only))
show("dump includes computed", oo.dump(Obj("out")))

payload = {"name": "x", "calc": "IN-CALC", "fn": "IN-FN"}
run("load output-only fields default unknown=RAISE", lambda: oo.load(payload))
show("load unknown=EXCLUDE", oo.load(payload, unknown="exclude"))
show("load unknown=INCLUDE", oo.load(payload, unknown="include"))

# deserialize-only direction
class InOnly(Schema):
    name = fields.Str()
    up = fields.Method(deserialize="lower")

    def lower(self, value):
        return value.lower()


io = InOnly()
show("up flags (dump_only, load_only)", (io.fields["up"].dump_only, io.fields["up"].load_only))
show("dump(Obj) omits 'up'", io.dump(Obj("Z")))
show("load({'up':'ALEC'})", io.load({"up": "ALEC"}))

# Method() with neither side: dump -> missing (key skipped); load -> passthrough
class BareMethod(Schema):
    x = fields.Method()


bm = BareMethod()
show("BareMethod x flags", (bm.fields["x"].dump_only, bm.fields["x"].load_only))
show("BareMethod.dump", bm.dump(Obj("whatever")))
show("BareMethod.load({'x': 123})", bm.load({"x": 123}))

# Function() with no callable at all
class BareFunction(Schema):
    x = fields.Function()


bf = BareFunction()
show("BareFunction x flags", (bf.fields["x"].dump_only, bf.fields["x"].load_only))
run("BareFunction.dump", lambda: bf.dump(Obj("w")))
show("BareFunction.load({'x': 123})", run("BareFunction.load", lambda: bf.load({"x": 123})))

# ---------------------------------------------------------------------------
section("P6. Missing context: arity gate and the 'No context available' error")
# ---------------------------------------------------------------------------
ctx_calls = []


class CtxFnSchema(Schema):
    only_ctx = fields.Function(lambda obj, context: ctx_calls.append(dict(context))
                               or f"{obj.name}:{context.get('k')}")
    one_arg = fields.Function(lambda obj: f"one({obj.name})")


cs = CtxFnSchema()  # no context kwarg -> self.context == {}
show("default schema.context", cs.context)
show("dump 2-arg fn with empty context", cs.dump(Obj("C")))
show("context seen by fn", ctx_calls[-1])

# replace context with None -> guard fires
cs.context = None
run("dump after schema.context=None", lambda: cs.dump(Obj("C")))

# unbound / standalone field with 2-arg function and no parent
standalone = fields.Function(lambda obj, context: (obj, context))
run("standalone unbound 2-arg Function.serialize",
    lambda: standalone.serialize("only_ctx", Obj("S")))

# context supplied via constructor (deprecation warning) and mutated later
with warnings.catch_warnings(record=True) as wrec:
    warnings.simplefilter("always")
    cs2 = CtxFnSchema(context={"k": "v1"})
    wnames = {str(w.category.__name__) for w in wrec}
show("constructor context warns categories", wnames)
show("dump with constructor context", cs2.dump(Obj("C")))
cs2.context["k"] = "v2"  # in-place mutation
show("after in-place mutation", cs2.dump(Obj("C")))
cs2.context = {"k": "v3"}  # replacement
show("after context replacement", cs2.dump(Obj("C")))

# Method reaches context via self.context inside the schema method
method_ctx_log = []


class MethodCtxSchema(Schema):
    label = fields.Method("get_label")

    def get_label(self, obj):
        method_ctx_log.append(dict(self.context))
        return f"{obj.name}-{self.context.get('suffix')}"


mcs = MethodCtxSchema()
mcs.context = {"suffix": "A"}
show("reuse #1", mcs.dump(Obj("first")))
mcs.context["suffix"] = "B"
show("reuse #2 (mutated context, new object)", mcs.dump(Obj("second")))
show("method context snapshots", method_ctx_log)
show("field object stable across reuse",
     mcs.fields["label"] is mcs.fields["label"])
show("bound target stable across reuse",
     mcs.fields["label"]._serialize_method.__self__ is mcs)

# ---------------------------------------------------------------------------
section("P7. Instance reuse inside Nested(Schema instance): shared field objects")
# ---------------------------------------------------------------------------
inner_log = []


class Inner(Schema):
    v = fields.Method("get_v")

    def get_v(self, obj):
        inner_log.append(("get_v", id(self), dict(self.context), obj))
        return f"v={obj.get('id') if isinstance(obj, dict) else getattr(obj, 'id', '?')}"


with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    inner = Inner(context={"x": "A"})

show("inner.context id", id(inner.context))

class OuterInstance(Schema):
    child = fields.Nested(inner)


outer = OuterInstance()
nfield = outer.fields["child"]
show("Nested._schema before first use", nfield._schema)
r = outer.dump({"child": {"id": 1}})
show("Outer dump with Nested(inner instance)", r)
y = nfield._schema
show("cached nested copy y is not inner", y is not inner)
show("y.context is inner.context (shallow-shared dict)", y.context is inner.context)
show("y.declared_fields is inner.declared_fields",
     y.declared_fields is inner.declared_fields)
show("shared Method field object y.fields['v'] is inner.fields['v']",
     y.fields["v"] is inner.fields["v"])
mv = inner.fields["v"]
show("after Nested init, Method target __self__ is y (rebound)",
     mv._serialize_method.__self__ is y)
show("but field.parent remains original inner (sticky)", mv.parent is inner)
show("inner_log last self id == id(y)", inner_log[-1][1] == id(y))

# Reusing the ORIGINAL inner schema directly now routes through y's bound method
r_direct = run("inner.dump({'id': 99}) after Nested rebind",
               lambda: inner.dump({"id": 99}))
show("inner.dump result", r_direct)
show("call ran on copy y? log self id matches y", inner_log[-1][1] == id(y))

# Reassign inner.context to a fresh dict: y keeps the old shared dict
inner.context = {"x": "B-NEW-DICT"}
show("after replacing inner.context, y.context is still old dict",
     y.context == {"x": "A"})
show("inner.dump sees via rebound method (self=y) y.context",
     inner.dump({"id": 100}))
show("latest log context", inner_log[-1][2])

# Same instance passed to two Nested fields on one schema -> last rebind wins
inner2 = Inner()


class OuterTwo(Schema):
    a = fields.Nested(inner2)
    b = fields.Nested(inner2)


ot = OuterTwo()
ot.dump({"a": {"id": 1}, "b": {"id": 2}})
ya, yb = ot.fields["a"]._schema, ot.fields["b"]._schema
shared_v = inner2.fields["v"]
show("ya is not yb", ya is not yb)
show("shared v target after full dump is yb (last bind)",
     shared_v._serialize_method.__self__ is yb)
show("ya.fields['v'] is shared v", ya.fields["v"] is shared_v)
show("yb.fields['v'] is shared v", yb.fields["v"] is shared_v)
# Direct use of ya after the fact: its dump iterates shared v whose target is yb
run("ya.dump({'id': 7}) after both nested bindings", lambda: ya.dump({"id": 7}))
show("ya.dump actually executed method on",
     "yb" if inner_log[-1][1] == id(yb) else ("ya" if inner_log[-1][1] == id(ya) else "?"))

# Class-based Nested (normal path): fresh schema + fresh field copies
class InnerClass(Schema):
    v = fields.Method("get_v")

    def get_v(self, obj):
        return f"class-inner-{obj}"


class OuterClass(Schema):
    child = fields.Nested(InnerClass)


oc = OuterClass()
r = oc.dump({"child": "OBJ"})
yc = oc.fields["child"].schema
show("class-path nested type", type(yc).__name__)
show("nested Method target self is nested schema itself",
     yc.fields["v"]._serialize_method.__self__ is yc)
show("outer dump", r)

# ---------------------------------------------------------------------------
section("P8. pre_dump(pass_many) can reshape the batch before fields run")
# ---------------------------------------------------------------------------
from marshmallow import pre_dump  # noqa: E402

shapes = []


class ReshapeSchema(Schema):
    item = fields.Method("get_item")

    @pre_dump(pass_many=True)
    def envelope(self, data, many=False, **kw):
        shapes.append(("pre_dump_many", type(data).__name__, len(data) if hasattr(data, "__len__") else None))
        return [Obj(f"wrapped-{i}") for i, _ in enumerate(data)]

    def get_item(self, obj):
        return obj.name


rr = ReshapeSchema().dump([{"raw": 1}, {"raw": 2}], many=True)
show("reshaped batch dump", rr)
show("pre_dump saw original list length", shapes[-1])

# ---------------------------------------------------------------------------
section("P9. ContextVar plumbing exists in this version?")
# ---------------------------------------------------------------------------
import marshmallow  # noqa: E402
import pathlib  # noqa: E402
src_dir = pathlib.Path(marshmallow.__file__).parent
hits = []
for p in src_dir.rglob("*.py"):
    txt = p.read_text()
    if "ContextVar" in txt or "contextvars" in txt:
        hits.append(str(p.relative_to(src_dir)))
show("package modules referencing contextvars/ContextVar", hits or "NONE")
show("marshmallow exports experimental context?",
     hasattr(marshmallow, "experimental") or "experimental" in dir(marshmallow))

# ---------------------------------------------------------------------------
section("P10. Dump-time ValidationError from a computed callable propagates raw")
# ---------------------------------------------------------------------------
class RaiseOnDump(Schema):
    calc = fields.Method("raise_calc")

    def raise_calc(self, obj):
        raise ValidationError("computed boom")


run("dump where Method raises ValidationError", lambda: RaiseOnDump().dump(Obj("x")))

class RaiseFnOnDump(Schema):
    calc = fields.Function(lambda obj: (_ for _ in ()).throw(ValidationError("fn boom")))


run("dump where Function raises ValidationError", lambda: RaiseFnOnDump().dump(Obj("x")))

# ---------------------------------------------------------------------------
section("P11. Nested(instance) deserialize-method rebinding is symmetric")
# ---------------------------------------------------------------------------
dlog = []


class InnerD(Schema):
    up = fields.Method(deserialize="do_up")

    def do_up(self, value):
        dlog.append((id(self), value))
        return value.lower()


inner_d = InnerD()


class OuterD(Schema):
    child = fields.Nested(inner_d)


od = OuterD()
show("outer load", od.load({"child": {"up": "ABC"}}))
yd = od.fields["child"].schema
shared_d = inner_d.fields["up"]
show("shared deserialize target rebound to copy yd",
     shared_d._deserialize_method.__self__ is yd)
show("field.parent stays original inner_d", shared_d.parent is inner_d)
show("deser call ran on copy", dlog[-1][0] == id(yd))
run("inner_d.load({'up':'ZZZ'}) after rebind", lambda: inner_d.load({"up": "ZZZ"}))
show("direct inner_d.load routed to copy yd?", dlog[-1][0] == id(yd))

# ---------------------------------------------------------------------------
section("P12. Class-path Nested context timing vs top-level Function")
# ---------------------------------------------------------------------------
class ChildCtx(Schema):
    v = fields.Function(lambda obj, ctx: ctx.get("k"))


class ParentCtx(Schema):
    child = fields.Nested(ChildCtx)
    top = fields.Function(lambda obj, ctx: ctx.get("k"))


pc = ParentCtx()
pc.context = {"k": "first"}
show("first dump (nested lazy-creates child with current context dict)",
     pc.dump({"child": {}}))
child_schema = pc.fields["child"].schema
show("child.context is pc.context (same dict ref, class path)",
     child_schema.context is pc.context)
pc.context = {"k": "second"}  # replace parent dict after child cached
show("after parent context REPLACED: top-level fn sees", pc.dump({})["top"])
show("after replacement: cached nested fn still sees old dict",
     pc.dump({"child": {}})["child"]["v"])
pc.context["k"] = "third"  # mutate the NEW parent dict in place
show("after in-place mutation of new dict: top sees", pc.dump({})["top"])
show("nested still bound to old dict, unaffected",
     pc.dump({"child": {}})["child"]["v"])

print("\nDONE")
