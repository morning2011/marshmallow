# computed-fields-binding.md — marshmallow 计算字段的绑定方式与数据来源分析

- **分析对象**：`marshmallow` 3.26.1（工作区 `/srv/fb2/morning2011/0155-marshmallow-12-1346f43c`，git 提交 `7a71dfc`，工作树初始干净）
- **运行环境**：Python 3.12.3（仓库 `.venv`，通过 `marshmallow.pth` 以可编辑方式指向 `src/`），Linux
- **分析方法**：① 通读 `src/marshmallow/schema.py`、`src/marshmallow/fields.py`、`src/marshmallow/utils.py`、`src/marshmallow/error_store.py` 的实际调用链；② 编写并执行独立探针 `.binding-analysis/probe.py`（输出存档 `.binding-analysis/probe-output.txt`），对每条结论做运行时取证；③ 审计仓库自带测试 `tests/`（全量 `pytest tests/ -q` → **1238 passed**）对相关组合的覆盖情况。
- **证据标签**：
  - `【源码】`：可直接在标注的 `文件:行号` 处核对的实现事实；
  - `【执行 P#】`：由 `.binding-analysis/probe.py` 第 P# 组实验实际运行观察到（输出见 `.binding-analysis/probe-output.txt`）；
  - `【测试】`：仓库测试材料中存在对应断言；
  - `【缺口】`：仓库测试材料未覆盖、由本次探针补证或仅能由代码推断的部分；
  - `【边界】`：超出本仓库/本版本证据范围、不能据此断言的事项。

---

## 0. 结论速览

本版本代码库中**不存在名为 `ComputedField` 的类**（全仓 `src/`、`tests/`、`docs/` 检索 `ComputedField` 零命中；`marshmallow.__all__` 也未导出）。题目所说的“计算字段”，在 3.26.1 中对应的是两类“值由回调产生、而非从对象属性直接读取”的字段：

- `marshmallow.fields.Method`（`src/marshmallow/fields.py:1976`）——回调是 **Schema 上的方法名（字符串）**，在字段绑定阶段通过 `getattr(schema, name)` 解析并捕获为**绑定方法**；
- `marshmallow.fields.Function`（`src/marshmallow/fields.py:2035`）——回调是**声明时直接传入的可调用对象**（函数/lambda/可调用类/`partial`），字段对象原样持有。

两者都继承 `Field`，并将类属性 `_CHECK_ATTRIBUTE` 设为 `False`（基类默认为 `True`，`fields.py:135`；两个子类分别声明于 `fields.py:1994`、`fields.py:2058`），因此序列化时基类不会去 `obj` 上按字段名取属性，而是以 `value=None` 进入各自的 `_serialize`（`fields.py:339-348`）。

四种阅读/复用条件改变的不是“字段是否存在”，而是**回调实际被调用时的目标对象、第一个参数的形状、以及上下文字典的来源**：

| 情形 | 计算回调的实际调用目标 | 回调收到的数据 | 上下文来源 | 结果形状 |
|---|---|---|---|---|
| `dump(obj)` 单对象 | Method：构造期捕获的 `schema.<method>` 绑定方法；Function：声明的 callable | 与 `dump` 传入的 **同一 `obj`**（对象或 dict）`【执行 P1/P3】` | Method 经绑定的 `self.context`；Function 仅当参数数 >1 时收到 `field.parent.context` `【源码 fields.py:2089-2095】` | `dict` |
| `dump(collection, many=True)` 批量 | 同一批字段对象、同一捕获目标，对每个元素各调一次 | 集合的**每个元素** `d`（对象身份与列表元素一致），不是整个列表 `【执行 P3】` | 同上；同一 context 字典对所有行生效 | `list[dict]` |
| `dump(None, many=True)` | 同上 | **`None`**（实现落入单对象分支，并不返回 `[]`）`【执行 P3】` | 同上 | `dict`（形状异常） |
| `load(data)` 单 dict | Method 的 `deserialize` 绑定方法；Function 的 `deserialize` callable | 该字段在 `data_key` 下的**原始值**；Method 只收 `value`，Function 二参时第二参是 **context 而非整行 data** `【执行 P4】` | Function 二参闸门读 `parent.context`；Method 反序列化方法**不收 context** | `dict` |
| `load(rows, many=True)` 批量 | 同上，逐行调用 | 每行中同名字段的 raw value；坏行不进入字段循环 `【执行 P4】` | 同上 | `list[dict]`；坏行产生带索引的 `_schema` 错误 |
| 只提供 `serialize`（“只提供输出”） | 仅进入 `dump_fields`；`load_fields` 中被剔除 | load 时该键不经过任何计算回调，按 `unknown` 策略处理 `【执行 P5】` | — | dump 有值；load 侧键被报未知/丢弃/原样保留 |
| 缺少上下文 | 二参 Function 的 arity 闸门 | 默认 `Schema()` 的 `context` 是 `{}`（非 `None`），回调**仍会被调用并拿到空 dict**；只有手动置 `context=None` 才抛 `ValidationError("No context available…")` `【执行 P6】` | `Schema.context` 普通实例属性；3.26.1 **没有任何 ContextVar 桥接实现** `【执行 P9】` | — |
| 同一 Schema 实例复用 | 绑定目标在 `Schema()` 时一次性捕获，之后不变 | 每次调用传入的新对象；context 每次调用实时读取 `【执行 P6】` | 原地突变对所有后续调用可见；整体替换对顶层 Function 立即可见 | — |
| 把 **Schema 实例**传给 `Nested(...)` 后复用 | Nested 惰性 `copy.copy(schema)` 得到副本并重新 `_init_fields()`，**共享的 Method 字段对象的捕获目标被改绑到副本**，而 `field.parent` 因 sticky 逻辑仍指向原实例 `【执行 P7/P11】` | 取决于调用入口（原 schema 或嵌套副本） | 浅拷贝共享同一个 context dict；替换原实例的 `context` 不会同步到已缓存的嵌套副本 `【执行 P7/P12】` | — |

---

## 1. 绑定生命周期：调用目标是在什么时候、对谁确定的

### 1.1 类创建期：字段实例被收集，但尚未绑定

`SchemaMeta.__new__` 扫描类命名空间中的 `FieldABC` 实例，把它们从类属性中删除并放入 `klass._declared_fields`（`src/marshmallow/schema.py:118-140`，收集逻辑 `schema.py:50-59`、`schema.py:64-84`）。

这一步之后，`SchemaClass._declared_fields["calc"]` 是**用户声明的原始字段对象，`parent/name/root` 均为 `None`**。`【执行 P1】` 实测：

```text
class _declared_fields holds SAME object as bound f?: False
class-level declared field parent: None
```

也就是说，`fields.Method("get_x")` 构造时**不会**去解析 `"get_x"` 这个方法名；此时传入不存在的方法名也不会报错。

### 1.2 Schema 实例化期：每个实例拿到字段的浅克隆副本

`Schema.__init__` 中的关键一步（`src/marshmallow/schema.py:454-455`，位于 only/exclude 校验之后）：

```python
# copy declared fields from metaclass
self.declared_fields = copy.deepcopy(self._declared_fields)
```

而 `Field.__deepcopy__` 被显式定义为**浅拷贝**（`src/marshmallow/fields.py:249-250`）：

```python
def __deepcopy__(self, memo):
    return copy.copy(self)
```

因此每个 `Schema()` 实例拥有独立的一组字段对象（`【执行 P2】`：`sa.fields["calc"] is not sb.fields["calc"]`，且类级原始字段的 `_serialize_method` 仍为 `None`）。仓库测试 `tests/test_schema.py:431-435` 的 `test_fields_are_not_copies` 只断言了 `s.fields is not s2.fields`（字典不同），并不断言字段对象身份。`【测试】`

### 1.3 `_init_fields`：方向过滤与绑定

`Schema.__init__` 末尾调用 `self._init_fields()`（`schema.py:483`；实现 `schema.py:1039-1112`）：

1. 按 `Meta.fields` / `only` / `additional` / `exclude` 确定字段名集合（`schema.py:1043-1069`）；`only`/`exclude` 中的点号嵌套选项先由 `_normalize_nested_options` 改写（`schema.py:1003-1018`）。
2. 逐字段取出 `self.declared_fields[name]`（未声明但出现在 `fields/only/additional` 中的名字回退为临时 `ma_fields.Inferred()`，`schema.py:1073`），调用 `self._bind_field`（`schema.py:1072-1075`）。
3. `_bind_field` 先应用 `Meta.load_only/dump_only`，再调用 `field_obj._bind_to_schema(field_name, self)`，最后触发 `on_bind_field` 钩子（`schema.py:1121-1146`）。
4. 按 `dump_only/load_only` 把同一批字段对象分进 `self.load_fields` 与 `self.dump_fields`（`schema.py:1077-1082`）：
   - `dump_only=True` → 只进 `dump_fields`（序列化时调用，反序列化时跳过）；
   - `load_only=True` → 只进 `load_fields`；
   - 两者皆 False → 两个字典都在。

### 1.4 `Method._bind_to_schema`：字符串方法名在此刻变成绑定方法

`src/marshmallow/fields.py:2011-2022`：

```python
def _bind_to_schema(self, field_name, schema):
    if self.serialize_method_name:
        self._serialize_method = utils.callable_or_raise(
            getattr(schema, self.serialize_method_name)
        )
    if self.deserialize_method_name:
        self._deserialize_method = utils.callable_or_raise(
            getattr(schema, self.deserialize_method_name)
        )
    super()._bind_to_schema(field_name, schema)
```

要点：

- `getattr(schema, name)` 得到的是**绑定到当前 Schema 实例的方法对象**，随后被字段长期持有。`【执行 P1】` 实测 `f._serialize_method.__self__ is s1`、`__func__.__qualname__ == 'MethodSchema.calc_value'`。
- 因此方法名写错或目标不可调用，会在 **`Schema()` 构造时立即抛 `AttributeError`/`TypeError`**，而不是等到第一次 `dump`。仓库测试覆盖了这两个失败点：`tests/test_serialization.py:507-530`（`Method("invalid")`、属性是字符串）与 `tests/test_deserialization.py:1290-1295`（deserialize 方法缺失）。`【测试】`
- 捕获发生在 `super()._bind_to_schema(...)` **之前**。基类绑定是 sticky 的（`fields.py:380-391`）：

  ```python
  self.parent = self.parent or schema
  self.name = self.name or field_name
  self.root = self.root or (self.parent.root if isinstance(self.parent, FieldABC) else self.parent)
  ```

  即字段一旦已有 `parent`，后续对另一个 schema 的 `_bind_to_schema` 不会替换 `parent`；但 `Method` 自己的 `_serialize_method/_deserialize_method` 却会**无条件重新捕获**（见 §4.4 的 Nested 复用陷阱）。

### 1.5 `Function` 不做目标解析，只做参数数闸门

`Function.__init__` 把传入的 callable 经 `utils.callable_or_raise` 后原样存为 `self.serialize_func/deserialize_func`（`fields.py:2078-2079`），绑定阶段没有重写 `_bind_to_schema`，只继承基类的 `parent/name/root` 设置。`【执行 P1】` 实测 `ff.serialize_func is plain_fn`、`ff.parent is sf`。

调用时的上下文闸门在 `fields.py:2089-2095`：

```python
def _call_or_raise(self, func, value, attr):
    if len(utils.get_func_args(func)) > 1:
        if self.parent.context is None:
            msg = f"No context available for Function field {attr!r}"
            raise ValidationError(msg)
        return func(value, self.parent.context)
    return func(value)
```

`utils.get_func_args` 基于 `inspect.signature(...).parameters` 计数，对普通函数/方法、`functools.partial`、可调用类实例分别处理（`src/marshmallow/utils.py:338-352`，`_signature` 在 `utils.py:335-336`）。计数口径是签名中的**全部参数**：普通函数即其业务形参；绑定方法/可调用类实例会跳过绑定的 `self`；`*args` 与 `**kwargs` 也各占一个参数位：

- `lambda obj: ...`（1 个参数）→ 永远单参调用，即使 schema 配了 context 也拿不到；
- `lambda obj, context: ...`（2 个参数）→ 走 context 分支；`def f(obj, ctx=None)`、`def f(obj, **kw)` 也会被判定为“需要 context”；
- 可调用类 `class S: def __call__(self, value)` 的签名跳过绑定的 `self`，计数为 1（`tests/test_schema.py:2489-2505` 覆盖）。`【测试】`

`Method` 没有这道闸门，也**不会**注入 context 参数：`Method._serialize` 固定以 `self._serialize_method(obj)` 调用（`fields.py:2024-2027`），Schema 方法里要访问上下文只能写 `self.context`（文档示例 `docs/custom_fields.rst:121-124` 正是如此）。

---

## 2. 不同读取方式下的真实调用链与对象形状

### 2.1 序列化入口 `Schema.dump`

`Schema.dump`（`schema.py:596-628`）的流程：

1. `many = self.many if many is None else bool(many)`（`schema.py:613`）。`self.many` 在构造时取 `opts.many`（`class Meta: many=True`）或构造参数 `many=`（`schema.py:456`、`schema.py:257`）。优先级：**显式 `dump(..., many=)` > `Schema(many=...)`/`Meta.many` > 默认 False**。
2. 若有 `@pre_dump` 钩子，先执行预处理器；没有钩子时 `processed_obj = obj`，**原始对象原样下传**（`schema.py:614-619`）。
3. `result = self._serialize(processed_obj, many=many)`（`schema.py:621`）。
4. 再跑 `@post_dump`（`schema.py:623-626`）。

核心递归 `Schema._serialize`（`schema.py:578-594`）：

```python
if many and obj is not None:
    return [self._serialize(d, many=False) for d in obj]
ret = self.dict_class()
for attr_name, field_obj in self.dump_fields.items():
    value = field_obj.serialize(attr_name, obj, accessor=self.get_attribute)
    if value is missing:
        continue
    key = field_obj.data_key if field_obj.data_key is not None else attr_name
    ret[key] = value
return ret
```

由此确定三种形状：

- **单条**：直接遍历 `dump_fields`，把同一个 `obj` 传给每个字段的 `Field.serialize(attr_name, obj, accessor=self.get_attribute)`（`fields.py:322-348`）。对 Method/Function，因 `_CHECK_ATTRIBUTE=False`，基类不取属性、不应用 `dump_default`，而是 `value=None` 后调用 `self._serialize(None, attr_name, obj)`——所以回调的第一个（也是唯一一个业务）参数是**完整的原始 `obj`**，不是 `None`，也不是字段同名属性。`【执行 P1/P3】` 记录到回调收到的 `id(obj)` 与传入对象一致。
- **批量**：列表推导对集合逐元素递归 `self._serialize(d, many=False)`；每一行复用同一个 Schema 的同一组字段对象、同一个 Method 捕获目标，只是 `obj` 换成元素 `d`。`【执行 P3】` 用身份记录验证：

  ```text
  dump([o1,o2], many=True) -> [{'tag': 'One', 'fn_tag': 'f'}, {'tag': 'Two', 'fn_tag': 'f'}]
  method saw element identities: True   # 回调看到的 id 序列 == [id(o1), id(o2)]
  ```

  可迭代对象不限于 list：tuple、generator 等任意可迭代对象都走同一推导（`【执行 P3】` 实测 tuple/generator；空列表返回 `[]`，`schema.py:585-586`；set 等其他可迭代类型由同一 `for d in obj` 机制覆盖，未单独取证）。
- **`many=True` 且 `obj is None`**：条件 `many and obj is not None` 不成立，**不返回 `[]`**，而是落到单对象分支，用 `obj=None` 遍历所有 dump 字段。`【执行 P3】`（使用能容忍 `None` 的 Method）：

  ```text
  [ok] dump(None, many=True) -> {'tag': 'NONE-OBJ'}
  Method received None? (many): True
  [ok] dump(None) single     -> {'tag': 'NONE-OBJ'}
  ```

  这意味着一个未做 None 防御的计算方法在 `schema.dump(None, many=True)` 下会以 `obj=None` 被调用并可能抛 `AttributeError`；且返回类型是 `dict` 而非批量预期的 `list`。仓库自带的共享 fixture 正是按这个契约写的：`tests/base.py:173-178` 的 `get_lowername` 与 `tests/base.py:214-224` 的 `get_is_old` 都显式 `if obj is None: return missing`，而 `tests/test_schema.py:327-334` 的 `test_serializing_none` 调用 `UserSchema().dump(None)` 并断言只剩带 `dump_default` 的 `id` 键——计算字段靠返回 `missing` 被 `schema.py:590-591` 跳过。`【测试】` 但该用例只覆盖**单条** `dump(None)`，没有覆盖 `dump(None, many=True)` 的 dict-vs-list 形状。`【缺口】`

- **`many=True` 但对象不可迭代**（如普通 `Obj` 实例）：列表推导在 `for d in obj` 处抛 `TypeError: 'Obj' object is not iterable`，该异常发生在字段调用之前，与计算字段无关。`【执行 P3】`

### 2.2 反序列化入口 `Schema.load`

`load` 直接委托 `_do_load(..., postprocess=True)`（`schema.py:761-794`；`_do_load` 见 `schema.py:900-1001`）。`validate()` 则以 `postprocess=False` 调用同一 `_do_load`（`schema.py:868-896`），所以计算字段的反序列化回调在 `validate` 时同样会执行，只是错误以字典返回而非抛出。

`_do_load` 的顺序：解析 `many/unknown/partial`（`schema.py:930-937`）→ `@pre_load`（`pass_many=True` 的钩子先跑，`schema.py:939-948` 与 `schema.py:1161-1187`）→ `_deserialize` → 字段级校验 → schema 级校验 → `@post_load` → 有错误则构造 `ValidationError` 并经 `handle_error` 抛出（`schema.py:949-999`）。

`Schema._deserialize`（`schema.py:647-759`）的批量与单条路径：

- **批量**（`schema.py:678-694`）：`many` 且 data 不是集合时，向 error_store 存 `["Invalid input type."]`（键为 `_schema`）并返回 `[]`；否则按 `enumerate(data)` 逐行递归，传入 `index=idx`。
- **单行非 Mapping**（如元素是 `42` 或字符串）：递归进入后 `isinstance(data, Mapping)` 为假，存类型错误并返回空 dict，**字段循环整个跳过**（`schema.py:697-698`）。`【执行 P4】`：

  ```text
  load(["ok", 42, {"name": "fine"}], many=True)
  -> ValidationError messages: {0: {'_schema': ['Invalid input type.']},
                                1: {'_schema': ['Invalid input type.']}}
     valid_data: [{}, {}, {'name': 'fine'}]
  load({"name": "x"}, many=True) -> {'_schema': ['Invalid input type.']}, valid_data: []
  ```

  这与 `tests/test_schema.py:255-270` 的 `test_load_many_invalid_input_type` / `test_load_many_empty_collection` 一致。`【测试】`
- **单 dict 字段循环**（`schema.py:701-743`）：注意循环变量是 `self.load_fields` 的**字段名 `attr_name`**，但取输入值用的键是 **`data_key`（若设置）否则字段名**（`schema.py:702-705`）：

  ```python
  field_name = field_obj.data_key if field_obj.data_key is not None else attr_name
  raw_value = data.get(field_name, missing)
  ```

  随后通过闭包 `getter` 调用 `field_obj.deserialize(val, field_name, data, **d_kwargs)`（`schema.py:724-732`），并由 `_call_and_store` 捕获 `ValidationError` 存入 error_store（`schema.py:558-576`、`schema.py:734-740`）。

对计算字段而言，`Field.deserialize`（`fields.py:350-376`）先做 required/allow_none/missing 处理，再调 `_deserialize`：

- `Method._deserialize`（`fields.py:2029-2032`）：

  ```python
  if self._deserialize_method is not None:
      return self._deserialize_method(value)
  return value
  ```

  **只把该字段的 raw value 传给 Schema 方法**；`attr`（data_key）和 `data`（整行 dict）虽然传进了 `_deserialize` 签名但被忽略。`【执行 P4】` 记录到 `('method-deser', "'x'", 'str')`，即方法收到的是字符串 `"x"` 而非 `{"doubled": "x", ...}`。
- `Function._deserialize`（`fields.py:2084-2087`）：有 `deserialize_func` 时走同一个 `_call_or_raise(func, value, attr)`——二参 callable 的第二参是 **`self.parent.context`**，不是整行 `data`。`【执行 P4】` 中 `deserialize=lambda val, ctx: ...` 每行都收到 `{'k': 'v'}`。
- 对比：自定义 `Field` 子类的 `_deserialize(value, attr, data)` 能拿到**整行原始 data**（`fields.py:415-434`）；Method/Function 的回调签名刻意收窄，这是“绑定方式不同”在反序列化侧的核心差异。

缺失键时：`raw_value is missing` 且不允许 partial 时，`Field.deserialize(missing, ...)` 触发 `_validate_missing`——`required=True` 抛 “Missing data for required field.”（被 `_call_and_store` 收集，`【执行 P4】` 实测 `{'calc': ['Missing data for required field.']}`）；否则返回 `load_default`（默认 `missing_` 哨兵），回到 `Schema._deserialize` 后 `if value is not missing:` 不成立，该键不写入结果（`schema.py:741-743`），**计算回调根本不被调用**。`【执行 P4】`：`load({"name": "a"})`（缺少 `doubled`）→ `{'name': 'a'}`，方法调用记录为空。

### 2.3 两个方向的参数对照

| 维度 | 序列化（dump） | 反序列化（load） |
|---|---|---|
| 遍历字典 | `schema.dump_fields`（`schema.py:588`） | `schema.load_fields`（`schema.py:701`） |
| 取数 | `Field.serialize` 对 `_CHECK_ATTRIBUTE=False` 直接给 `value=None`（`fields.py:346-348`） | `data.get(data_key or name, missing)`（`schema.py:705`） |
| Method 回调签名 | `schema.<serialize_method>(obj)`，`obj`=当前元素/对象（`fields.py:2026`） | `schema.<deserialize_method>(value)`，`value`=该键原始值（`fields.py:2031`） |
| Function 回调签名 | `func(obj)` 或 `func(obj, context)`（`fields.py:2082,2094`） | `func(value)` 或 `func(value, context)`（`fields.py:2086,2094`） |
| 整行/整对象可见性 | 回调能拿到整个待序列化对象（批量时是单个元素） | Method/Function **拿不到整行 data**；只有自定义 Field 子类的 `_deserialize(..., data)` 能 |
| 回调抛 `ValidationError` | **不经过 error_store，原样向上传播**（dump 路径无 `_call_and_store`）`【执行 P10】` | 被 `_call_and_store` 按字段名/行索引收集，最终统一抛 `ValidationError`（`schema.py:569-576,996-999`） |
| 回调抛其他异常（如 `AttributeError`/`KeyError`/`TypeError`） | 原样传播（`tests/test_serialization.py:88-94,533-541` 覆盖 AttributeError 不被吞） | 不被 `_call_and_store` 特殊处理（它只捕获 `ValidationError`），同样原样传播 |

`dumps`/`loads` 只是在 `dump`/`load` 外加一层 `render_module`（默认 `json`，`schema.py:630-645,796-827`）：绑定与回调目标完全相同；JSON 往返后元组变列表、键变字符串，但计算字段运行在原生 Python 对象/ dict 上，不受序列化渲染影响。

---

## 3. 四个改变数据来源的条件

### 3.1 批量输入（`many=True`）：数据来源从“集合”坍缩为“元素”，且钩子可以再次改写形状

批量本身不改写字段绑定（字段对象与捕获目标在构造期已定），但改变回调的输入形状与调用次数：

1. **坍缩规则**：`Schema._serialize` 的列表推导（`schema.py:585-586`）与 `_deserialize` 的逐行递归（`schema.py:683-693`）保证计算回调看到的是**元素/行内值**，而不是批集合。`【执行 P3/P4】`
2. **`many` 的默认值可以来自 `Meta.many`/构造参数**，而显式参数优先级更高：`UserSchema(many=True).dump(user, many=False)` 仍按单对象序列化（`tests/test_schema.py:203-207` 的 `test_dumping_single_object_with_collection_schema`，且断言与 `UserSchema().dump(user)` 相等——该 `UserSchema` 含两个计算字段）；`test_default_many_symmetry`（`tests/test_schema.py:337-345`）覆盖构造 `many=True` 与显式 `many` 的 dump/load/loads 对称性，但用 `only=("name",)` 把计算字段排除在外。`【测试】`
3. **预处理钩子能在字段运行前整体替换批次**。`@pre_dump(pass_many=True)` 的钩子收到的是整个集合（`schema.py:1302-1305`）；而非 `pass_many` 的 pre_dump 钩子在 many 时被逐元素调用（`schema.py:1294-1301`）。`【执行 P8】` 中一个 `pass_many=True` 的 `pre_dump` 把 `[{"raw":1},{"raw":2}]` 改写成 `[Obj("wrapped-0"), Obj("wrapped-1")]`，随后计算字段看到的是改写后的对象：

   ```text
   pre_dump saw original list length: ('pre_dump_many', 'list', 2)
   reshaped batch dump: [{'item': 'wrapped-0'}, {'item': 'wrapped-1'}]
   ```

   反序列化侧 `@pre_load` 的执行顺序相反（`pass_many=True` 先跑，`schema.py:1170-1187`）。这意味着“批量输入时计算字段的数据来源”还可能被用户钩子二次决定。
4. **错误定位**：批量 load 的字段错误带行索引（`ErrorStore.store_error` 在 `index is not None` 时包一层 `{index: messages}`，`src/marshmallow/error_store.py:17-25`）；`Meta.index_errors=False` 时索引被置空（`schema.py:676-677`；`tests/test_schema.py:400-414`）。

**测试覆盖现状**：批量 + 计算字段的 dump happy path 有若干间接覆盖——`tests/test_schema.py:157-162` 的 `test_dump_many` 用完整 `UserSchema`（含 `is_old = fields.Method(...)` 与 `lowername = fields.Function(...)`，`tests/base.py:196-197`）对 `[User("Mick"), User("Keith")]` 做 `many=True` dump，并断言 `data[0] == s.dump(u1)`（同一实例随后单条 dump）；`test_dumps_many`（`tests/test_schema.py:218-224`）经 JSON 渲染走同一路径；`test_dumping_single_object_with_collection_schema`（`tests/test_schema.py:203-207`）覆盖集合默认 schema 用 `many=False` 回退单条。但这些断言只比较输出等值，**不断言回调目标、参数身份、调用次序、上下文、dict 行输入或 `None+many` 形状**。批量 load 方面，`test_load_many`（`tests/test_schema.py:233-239`）与 `test_load_many_stores_error_indices`（`tests/test_schema.py:142-154`）虽用 `UserSchema`，但 `UserSchema` 的两个计算字段都是**仅 serialize**（自动 `dump_only`），不参与 `load_fields`，所以**批量反序列化计算回调（Method/Function 的 deserialize 侧）在仓库测试中没有端到端覆盖**；字段级的反序列化上下文测试也都是单条、手工 parent（见 §6.3）。`【缺口】`

### 3.2 只提供输出（仅 `serialize`）：字段被自动标记为 `dump_only`，读取侧数据源切换为“原始输入键 + unknown 策略”

`Method.__init__` 与 `Function.__init__` 用同一套 XOR 逻辑根据“给了哪一侧回调”自动设置方向标志（`fields.py:2002-2005`、`fields.py:2074-2076`）：

```python
kwargs["dump_only"] = bool(serialize) and not bool(deserialize)
kwargs["load_only"] = bool(deserialize) and not bool(serialize)
```

| 声明方式 | `dump_only` | `load_only` | dump 时 | load 时 |
|---|---|---|---|---|
| `Method("m")` / `Function(fn)`（仅 serialize） | True | False | 调用输出回调 | **不在 `load_fields`**；输入键按 unknown 处理 |
| `Method(deserialize="m")` / `Function(deserialize=fn)`（仅 deserialize） | False | True | **不在 `dump_fields`** | 调用输入回调（`tests/test_deserialization.py:1297-1304` 端到端覆盖）`【测试】` |
| 两侧都给 | False | False | 输出回调 | 输入回调 |
| 两侧都不给：`Method()` | False | False | `_serialize_method is None` → 返回 `missing_`，键被跳过（`fields.py:2024-2027`）`【执行 P5】` | `_deserialize_method is None` → 原值透传（`fields.py:2029-2032`）`【执行 P5】` |
| 两侧都不给：`Function()` | False | False | 以 `None` 为 func 进入 arity 检查，`inspect.signature(None)` 抛 **`TypeError: None is not a callable object`** `【执行 P5】` | `deserialize_func` 为假 → 原值透传（`fields.py:2085-2087`） |

仅输出字段在 load 时的行为由 `unknown` 决定（`schema.py:744-758`；`【执行 P5】`）。对 `{"name":"x","calc":"IN-CALC","fn":"IN-FN"}`（`calc`/`fn` 均为仅输出计算字段）：

```text
load(...) 默认 unknown=RAISE -> ValidationError:
  {'fn': ['Unknown field.'], 'calc': ['Unknown field.']}
load(..., unknown="exclude") -> {'name': 'x'}            # 计算键被静默丢弃
load(..., unknown="include") -> {'name': 'x',
                                 'fn': 'IN-FN', 'calc': 'IN-CALC'}  # 原始值原样进入结果
```

注意 RAISE 报错的字段名是 **data_key/字段名本身**（计算字段不在 `load_fields`，因此出现在 `set(data) - fields` 未知键集合中，`schema.py:745-758`）。这正是题目所说“只提供输出会改变可读取的数据来源”：在反序列化这条读取方式里，该字段不再绑定任何计算目标，数据要么不可见（EXCLUDE/RAISE），要么以**未经计算的原始输入**形态出现（INCLUDE）。

两个边缘事实：

- `Function` 类文档字符串称“未提供 callable 时将设置 `load_only=True`”（`fields.py:2039-2043`），但代码对 `Function()`（两侧皆空）实际设置的是两个标志皆 False，且 dump 直接 TypeError；该零参用法没有任何测试。`【源码】+【缺口】`
- 仓库测试对方向标志的断言停留在**字段实例属性**层面（`tests/test_serialization.py:73-81,115-117,514-522`；`tests/test_deserialization.py:1011-1019`），对“仅输出字段参与 `Schema.load` 时的 unknown 交互”没有组合测试；本次 P5 补证。`【缺口】`

### 3.3 缺少上下文：闸门判的是 `parent.context is None`，而常规构造永远给 `{}`

上下文的存储与读取链路：

- `Schema.__init__(context=None, ...)` 中，传**真值** context 会发 `RemovedInMarshmallow4Warning`（3.26 中继承 `DeprecationWarning`，见 `src/marshmallow/warnings.py:1-10`），随后无条件 `self.context = context or {}`（`schema.py:470-477`）。所以正常构造后 `schema.context` 至少是 `{}`，不可能为 `None`（除非用户之后手动赋值 `schema.context = None`）。
- `Field.context` 是只读属性（`fields.py:438-443`）：

  ```python
  @property
  def context(self) -> dict | None:
      if self.parent:
          return self.parent.context
      return None
  ```

  但 `Function._call_or_raise` **没有使用这个属性**，而是直接访问 `self.parent.context`（`fields.py:2091`）。

由此得到三种“缺少上下文”的不同实际行为，`【执行 P6】` 全部实测：

1. **`Schema()` 不传 context + 二参 Function**：`self.parent.context == {}`，`is None` 为假，回调被调用，第二参是空 dict：

   ```text
   default schema.context: {}
   dump 2-arg fn with empty context -> {'only_ctx': 'C:None', 'one_arg': 'one(C)'}
   context seen by fn: {}
   ```

   回调若立即索引不存在的键（如示例中的 `context["key"]`），会抛 `KeyError` 而非 marshmallow 的 `ValidationError`——“没有上下文”在这种用法下表现为**空上下文导致的业务键缺失**，而不是框架报错。
2. **手动 `schema.context = None`**：闸门触发，抛预期的 `ValidationError: No context available for Function field 'only_ctx'`。仓库有精确对应用例 `tests/test_schema.py:2476-2487`（`test_function_field_raises_error_when_context_not_available`）。`【测试】`
3. **未绑定到 Schema 的独立二参 Function 直接 `field.serialize(...)`**：`self.parent is None`，`fields.py:2091` 直接解引用 `self.parent.context`，抛的是 **`AttributeError: 'NoneType' object has no attribute 'context'`**，而不是友好的 ValidationError：

   ```text
   [RAISES AttributeError] standalone unbound 2-arg Function.serialize:
     'NoneType' object has no attribute 'context'
   ```

   仓库的两个 Function-context 单测都先手工 `field.parent = Parent(context={...})`（`tests/test_serialization.py:119-128`、`tests/test_deserialization.py:999-1009`），因此从未经过“无 parent”路径。`【缺口】`

上下文的**实时性**对两类回调不同但都可见：

- 顶层 Function 每次调用都经 `self.parent.context` 现取；`【执行 P6】` 中同一 schema 先 `context={"k":"v1"}` 构造、再原地 `["k"]="v2"`、再整体替换为 `{"k":"v3"}`，三次 dump 分别得到 `v1/v2/v3`。
- Method 回调是绑定方法，内部 `self.context` 就是该 schema 实例的属性，同样实时；`【执行 P6】` 复用同一 `mcs` 两次 dump（不同对象 + 中途改 context）得到 `first-A`、`second-B`，方法内记录的 context 快照为 `[{'suffix': 'A'}, {'suffix': 'B'}]`，且字段对象与捕获目标两次调用间不变。`tests/test_schema.py:2450-2474` 的 `TestContext` 在**同一 serializer 上连续 dump 两个不同对象**（context 只设置一次、不中途变更），覆盖了“实例复用 + 上下文 + 计算字段”的基本快乐路径。`【测试】`

**ContextVar 现状**：弃用警告与文档（`schema.py:471-475`、`docs/custom_fields.rst:102-107`、`docs/extending/using_context.rst:1-20`）都指引用户改用 `contextvars.ContextVar`，并称 marshmallow 4 提供 `marshmallow.experimental.context` helper；但在 3.26.1 的包代码中，`contextvars/ContextVar` 仅出现在那条警告字符串里，**没有任何 import 或桥接实现**，`marshmallow` 也没有 `experimental` 属性（`【执行 P9】` 扫描 `src/marshmallow/**/*.py`）。因此本版本中计算字段的上下文传递**只有 `Schema.context` 字典这一条内置通道**（外加闭包/全局状态等用户自行手段）；“用 ContextVar 传上下文”在 3.26.1 不会被框架自动注入到 Method/Function。`【源码】+【边界】`

### 3.4 实例复用：三种复用粒度，绑定稳定性不同

#### (a) 同一 Schema 实例多次调用 —— 绑定恒定，数据随入参与 context 变化

字段只在 `__init__` 中绑定一次；`Method._serialize_method` 是指向该实例的绑定方法，之后多次 `dump/load` 不会重新绑定（除非该字段被另一个 `_init_fields` 流程重新绑定，见下）。`【执行 P6】` 验证复用前后 `mcs.fields["label"]` 同一对象、`._serialize_method.__self__ is mcs` 恒真。Method/Function 字段自身不保存每次调用的状态，因此复用本身不造成串数据；真正可变的是用户回调写在 schema/字段上的状态以及 `schema.context`。

#### (b) 不同 Schema 实例 —— 字段副本独立，捕获目标各自指向自己的实例

`copy.deepcopy(_declared_fields)` + `Field.__deepcopy__→copy.copy` 保证两个 `Schema()` 的字段对象不同，Method 捕获的绑定方法 `__self__` 分别是各自的 schema（`【执行 P2】`）。配合 `tests/test_schema.py:370-375` 的 `test_nested_on_bind_field_hook`（两个不同 context 的 schema 在 `on_bind_field` 中读到各自 context），实例隔离是有测试支撑的。`【测试】`

#### (c) 把 Schema **实例**传给 `Nested(...)` 并复用 —— 浅拷贝共享与“改绑不换 parent”陷阱

这是“实例复用改变可读取数据来源”最微妙、且仓库测试未断言的部分。`Nested.schema` 是惰性缓存属性（`fields.py:584-639`），首次 dump/load 嵌套字段时才创建内部 schema：

```python
if not self._schema:
    context = getattr(self.parent, "context", {})          # fields.py:593
    ...
    if isinstance(nested, Schema):
        self._schema = copy.copy(nested)                    # fields.py:605 浅拷贝
        self._schema.context.update(context)                # fields.py:606
        ...
        self._schema._init_fields()                         # fields.py:618 重新绑定全部字段
    else:
        ...
        self._schema = schema_class(..., context=context, ...)  # fields.py:631-638 类路径
return self._schema
```

当传入的是 **Schema 实例**（`fields.Nested(InnerSchema())`，文档允许但建议 `only/exclude` 传类，见 `fields.py:515-527`）时，`copy.copy` 是浅拷贝：探针 `【执行 P7】` 实测：

```text
cached nested copy y is not inner: True
y.context is inner.context (shallow-shared dict): True
y.declared_fields is inner.declared_fields: True
shared Method field object y.fields['v'] is inner.fields['v']: True
after Nested init, Method target __self__ is y (rebound): True
but field.parent remains original inner (sticky): True
inner_log last self id == id(y): True
```

机制链：

1. 副本 `y` 与原实例 `inner` 共享 `context` 字典、`declared_fields` 字典以及其中的**同一批字段对象**（`copy.copy` 只复制实例 `__dict__` 的引用）。
2. `y._init_fields()` 对这些共享字段再次调用 `_bind_to_schema`；`Method._bind_to_schema` 用 `schema=y` **重新捕获** `_serialize_method`（指向 `y` 的绑定方法），而基类的 sticky 逻辑保留 `field.parent = inner`（首次绑定时设置）。
3. 此后无论从 `outer.dump(...)` 的嵌套路径还是直接 `inner.dump(...)` 触发，`Method._serialize` 调用的 `self._serialize_method` 都在 `y` 上执行——`【执行 P7】` 在 Nested 使用后直接调 `inner.dump({"id": 99})`，方法内记录的 `self` 是副本 `y`：

   ```text
   [ok] inner.dump({'id': 99}) after Nested rebind -> {'v': 'v=99'}
   call ran on copy y? log self id matches y: True
   ```

   反序列化侧完全对称：`【执行 P11】` 中 `Nested(inner_d)` 经 `outer.load` 后，共享 Method 字段的 `_deserialize_method.__self__` 变为副本 `yd`、`parent` 仍是 `inner_d`，随后 `inner_d.load({"up":"ZZZ"})` 实际在 `yd` 上执行 `do_up`。
4. **context 的陈旧性**：浅拷贝共享的是“当时那个 dict 对象”。若之后用新字典整体替换原实例的 context（`inner.context = {"x": "B-NEW-DICT"}`），副本 `y.context` 仍指向旧 dict；而被改绑的 Method 运行在 `y` 上、读 `y.context`，于是直接复用原 `inner` 调用时读到旧上下文 `{'x': 'A'}`（`【执行 P7】`）。原地突变共享 dict 则双方都可见。
5. **多个 Nested 共享同一个 Schema 实例时“最后绑定者胜”**：`【执行 P7】` 中 `OuterTwo` 同时有 `a = fields.Nested(inner2)`、`b = fields.Nested(inner2)`，两个 Nested 各自 `copy.copy` 出 `ya/yb`，但共享同一组 Method 字段对象；`ot.dump(...)` 顺序触发两次 `_init_fields`，最终共享字段的捕获目标指向 `yb`。dump 完成后直接调 `ya.dump({"id": 7})`，其中的计算 Method 实际在 **`yb`** 上执行：

   ```text
   ya is not yb: True
   shared v target after full dump is yb (last bind): True
   [ok] ya.dump({'id': 7}) after both nested bindings -> {'v': 'v=7'}
   ya.dump actually executed method on: 'yb'
   ```

   顺序执行的正常 `outer.dump` 中每个 Nested 都在自己改绑后立即使用，输出仍然正确； hazard 出现在“绑定被后续 Nested 改写后再经旧入口调用”的复用场景。

对照**类路径** `fields.Nested(InnerClass)`（最常见用法）：每次外层 Schema 实例化时 Nested 字段是独立副本，首次使用时 `schema_class(context=context, ...)` 构造全新内层 Schema（`fields.py:620-638`），其字段经 `deepcopy` 独立、捕获目标指向内层 schema 自身（`【执行 P7】`：`nested Method target self is nested schema itself: True`）。但 context 传递仍有**缓存时序**：类路径把父 schema 当前的 context dict **引用**传入内层（`Schema.__init__` 中 `self.context = context or {}` 不复制字典，`schema.py:477`），Nested 的 `_schema` 又被缓存。`【执行 P12】` 实测：首次 dump 时 `child_schema.context is pc.context` 为 True；之后把 `pc.context` **整体替换**为新 dict，顶层 Function 经 `field.context` 属性每次现取 → 看到 `second`，而已缓存的 nested Function 仍持有旧 dict → 输出 `first`；再对新 dict 原地突变 `["k"]="third"`，顶层看到 `third`，nested 仍为 `first`。

仓库测试中与 Nested-实例复用/上下文最接近的是 `tests/test_schema.py:2531-2570`（`List/Dict + Nested(InnerSchema())`，先设置 `inner.context` 并单独 `inner.load`，再设置 `outer.context` 走 outer load，回归 issue #820）和 `tests/test_schema.py:2573-2588`（`Nested(InnerSchema(context={...}))` 中放一个 `__deepcopy__` 抛错的对象，回归 issue #1404）。它们断言的是上下文可达/不崩溃，**没有断言字段对象身份、捕获目标 `__self__`、副本共享或替换后的陈旧性**；且这些用例中对内层实例的直接使用都发生在 Outer 触发 Nested 之前。`【测试】+【缺口】`

此外，`fields.Inferred`（`fields.py:2121-2146`）持有 `_field_cache`，对按值类型临时创建的子字段也会 `_bind_to_schema(self.name, self.parent)` 并跨多次序列化复用缓存字段——这是另一种“字段对象跨调用 memo 化”，其绑定 parent 指向所属 schema，行为稳定，但同样没有专门的复用测试。`【源码】`

---

## 4. 上下文传递全景

```
                         Schema 实例 (schema.py)
   ┌──────────────────────────────────────────────────────────────┐
   │ self.context : dict            ← 构造参数(弃用警告) 或事后赋值  │
   │   ▲ 普通实例属性，可原地突变或整体替换                          │
   │   │                                                            │
   │  Field.context property (fields.py:438)                       │
   │   return self.parent.context                                  │
   │   │                                                            │
   │  ┌──────────────┴───────────────┐                            │
   │  │ 顶层 Method 字段              │ 顶层 Function 字段           │
   │  │  捕获 schema.<m> 绑定方法      │  持有原始 callable          │
   │  │  回调内用 self.context ───────┼──► 绑定方法的 self = Schema │
   │  │  (无 context 形参)            │                            │
   │  │                              │  arity>1 时:                │
   │  │                              │  func(value, parent.context)│
   │  └──────────────────────────────┘                            │
   │                                                              │
   │  Nested 字段 (fields.py:584-639)                             │
   │   首次使用时惰性创建/缓存内层 Schema:                          │
   │   • 传类  → InnerSchema(context=parent.context 的 dict 引用)  │
   │   • 传实例 → copy.copy(实例) + context.update(parent.context) │
   │   内层 Schema 拥有自己的 context 属性与独立字段副本(类路径)     │
   └──────────────────────────────────────────────────────────────┘

   3.26.1 中不存在 contextvars → 计算字段的自动上下文通道仅此一条
   （@pre_dump/@post_dump/@validates_schema 等钩子内同样用 self.context）
```

上下文在批量场景下不按行变化：`many=True` 的逐元素/逐行递归复用同一 Schema 与同一 context dict，所有行的计算回调看到同一份上下文（`【执行 P4】` 两行的 Function context 记录均为 `{'k': 'v'}`）。需要“每行不同上下文”时，只能把行级数据放进 `obj`/输入值本身，或由 `pre_*` 钩子改写数据。

---

## 5. 对象形状变化汇总（按读取路径）

| 入口调用 | 入口数据形状 | 框架内部变换 | 计算回调实际收到的形状 |
|---|---|---|---|
| `Schema().dump(obj)` | 任意对象 / dict | 无（无钩子时原样） | Method：整个 `obj`；Function：整个 `obj` |
| `Schema().dump(x, many=True)` | 可迭代集合 | 列表推导逐元素递归 | 每个**元素** `d`（对象/dict 原样） |
| `Schema(many=True).dump(x)` | 同上（many 默认来自实例） | 同上 | 同上 |
| `Schema().dump(None, many=True)` | `None` | many 条件短路，走单对象分支 | `None`；输出为 dict |
| `Schema().dump(<不可迭代>, many=True)` | 单对象 | 列表推导迭代失败 | 回调不执行，`TypeError` |
| `@pre_dump(pass_many=True)` | 整个集合 | 钩子可返回任意新集合 | 钩子返回集合的元素 |
| `Schema().load(d)` | `Mapping` | 逐字段 `data.get(data_key)` | Method deser：该键 raw value；Function deser：raw value（+context） |
| `Schema().load(rows, many=True)` | 可迭代 Mapping | 逐行递归 + 行索引 | 每行该键 raw value；非 Mapping 行跳过字段 |
| `Schema().load(<非集合>, many=True)` | 任意 | 存 `_schema` 类型错误 | 回调不执行，`valid_data=[]` |
| `Schema().loads(json_str)` | JSON 字符串 | `render_module.loads` | 解析后的 dict / list[dict] |
| `Schema().dumps(obj)` | 对象/集合 | 先 dump 再 `render_module.dumps` | 同 dump |
| `Schema().validate(data)` | 同 load | `_do_load(postprocess=False)` | 同 load，但错误返回 dict 而非抛出 |

---

## 6. 证据分级：哪些是实现已证明的，哪些是测试材料覆盖不到的

### 6.1 由源码直接证明（可按行复核）

- 字段在元类期收集、在 `Schema.__init__` 经 `deepcopy`（Field 浅拷贝协议）产生每实例副本、在 `_init_fields` 绑定并按方向分流：`schema.py:118-140,454-483,1039-1112`；`fields.py:249-250,380-391`。
- Method 在绑定期解析并捕获绑定方法、调用时只传 `obj`/`value`：`fields.py:2011-2032`。
- Function 原样持有 callable、按签名参数数决定是否注入 `parent.context`、闸门判 `is None`：`fields.py:2081-2095`；`utils.py:335-352`。
- dump 批量逐元素、`None+many` 落单对象分支、dump 无错误收集：`schema.py:578-594,596-628`。
- load 批量逐行/坏行处理、按 data_key 取值、计算 deser 只收 value、错误收集：`schema.py:647-759,900-1001`；`error_store.py:17-25`。
- context 构造即 `{} or context`、构造参数弃用警告：`schema.py:470-477`；`Field.context` 属性：`fields.py:438-443`。
- Nested 惰性 schema、context 继承、实例路径浅拷贝 + 重新 `_init_fields`、类路径带 context 构造、缓存：`fields.py:584-639`。
- 3.26.1 无 ContextVar 集成、无 `experimental` 模块（全仓检索 + 探针 P9）。

### 6.2 由本次探针执行证明（脚本 `.binding-analysis/probe.py`，输出 `.binding-analysis/probe-output.txt`，运行方式 `.venv/bin/python .binding-analysis/probe.py`）

| 实验 | 证明的行为 |
|---|---|
| P1 | Method 捕获目标是当前 schema 的绑定方法；类级原始字段未绑定；Function 原样持有 callable；单条 dump 回调收到原对象 |
| P2 | 不同 Schema 实例字段对象与捕获目标相互独立；附：字段与目标方法**同名**时类命名空间中 `def` 遮蔽字段赋值，字段静默不注册（`CollisionSchema.fields == {}`，dump 返回 `{}`） |
| P3 | 批量 dump 回调逐元素收到元素身份；tuple/generator/空列表行为；`dump(None, many=True)` 以 `None` 调回调并返回 dict；不可迭代单对象触发 TypeError |
| P4 | 批量/单条 load 中 Method deser 只收 raw value、Function 二参收 context；缺键不调用；required 收集错误；坏行索引错误与 `valid_data` 形状 |
| P5 | 仅输出字段的 dump_only 标志与 load 时 RAISE/EXCLUDE/INCLUDE 三种结果；仅输入方向；`Method()` 双向透传/跳过；`Function()` 零参 dump 抛 TypeError、load 透传 |
| P6 | 默认 `{}` 下二参 Function 仍被调用；`context=None` 触发友好 ValidationError；未绑定字段触发 AttributeError；构造 context 警告；context 突变/替换对复用 schema 的实时可见性；Method 经 `self.context` 读取 |
| P7 | `Nested(Schema实例)` 的浅拷贝共享 context/declared_fields/字段对象；Method 捕获目标改绑副本而 parent sticky；原实例直接调用被路由到副本；context 替换陈旧；两个 Nested 共享实例时最后绑定者胜 |
| P8 | `pre_dump(pass_many=True)` 可在计算字段运行前整体改写批次形状 |
| P9 | 包内无 contextvars 实现、无 `marshmallow.experimental` |
| P10 | dump 路径中 Method/Function 抛出的 `ValidationError` 原样传播（不被收集） |
| P11 | Nested-实例路径对 `_deserialize_method` 的改绑与 P7 对称，原实例 `load` 被路由到副本 |
| P12 | 类路径 Nested 与父 schema 共享 context dict 引用；父级整体替换 context 后已缓存 nested 仍读旧 dict，顶层 Function 读新 dict |

### 6.3 仓库测试材料已经覆盖的部分（全量 1238 passed；相关子集 209 passed）

- Method/Function 的字段级序列化/反序列化基本行为、方向标志、不可调用/缺方法的构造期报错、AttributeError 不被吞：`tests/test_serialization.py:69-132,507-547`；`tests/test_deserialization.py:989-1019,1267-1304`。
- 上下文的 schema 级快乐路径（Method 读 `self.context`、二参 Function 读 context、同实例连续复用两个对象）：`tests/test_schema.py:2441-2474`。
- `context=None` 的 “No context available” 错误与单参可调用类在无 context 下正常调用：`tests/test_schema.py:2476-2505`。
- `field.context` 属性随 schema context 变化：`tests/test_schema.py:2507-2514`。
- Nested **类路径**继承 context（含 Function 二参）：`tests/test_schema.py:2516-2528`；List/Dict + `Nested(实例)` 的 load 上下文回归（#820）：`tests/test_schema.py:2531-2570`；context 中不可 deepcopy 对象（#1404）：`tests/test_schema.py:2573-2588`。
- 完整 `UserSchema`（含两个计算字段）的批量 dump happy path 与单条等价性：`tests/test_schema.py:157-162`（`test_dump_many`）、`218-224`（`test_dumps_many`）、`203-207`（集合默认 + 显式 `many=False`）；`dump(None)` 下计算字段靠返回 `missing` 被跳过：`tests/test_schema.py:327-334` + `tests/base.py:173-224`。
- 批量 load 的基本形状/错误索引：`tests/test_schema.py:142-154,233-239,255-270,390-414`（注意 `UserSchema` 计算字段为 dump_only，不经过这些 load 用例的计算回调）。
- 每实例字段字典独立：`tests/test_schema.py:431-435`。

### 6.4 测试材料无法覆盖、或只能由本次分析补证/仍存疑的部分

**A. 仓库测试未断言、由探针补证的行为（建议作为报告的核心新增认识）**

1. 批量路径下计算回调的**参数身份与调用次序**、`dump(None, many=True)` 的 dict 形状异常；
2. 计算反序列化回调**拿不到整行 data**（Method 只收 value、Function 第二参是 context）这一形状边界的显式验证；
3. 仅输出字段在 `load` 时与 `unknown=RAISE/EXCLUDE/INCLUDE` 的完整交互；`Method()`/`Function()` 零参配置的实际行为差异（后者 dump 即 TypeError，且与文档 “load_only” 描述不符）；
4. 默认空 context `{}` 与 `context=None` 的本质区别，以及**未绑定二参 Function 抛 AttributeError 而非 ValidationError**；
5. 同一 schema 复用中 context 原地突变 vs 整体替换的传播差异；
6. **`Nested(Schema 实例)` 复用导致的共享字段对象改绑、`parent` sticky 与捕获目标漂移、多 Nested 共享实例的“最后绑定者胜”、context 字典替换后的陈旧路由**（P7/P11/P12）——这是现有测试完全没有触及的身份/绑定层面；
7. dump 与 load 对计算回调 `ValidationError` 的处理差异（裸传播 vs 索引收集）。

**B. 测试材料本身的性质限制 `【边界】`**

- 任务工作区内**没有附带额外的隐藏测试、补丁或任务说明文件**：git 状态干净、无未跟踪测试材料，任务输入只有用户的分析要求本身。因此本文所称“测试材料”即仓库自带 `tests/`；若评测方持有外部隐藏测试，其断言集合未知，本文不对其通过与否作承诺。
- 探针在 **Python 3.12.3 / Linux / marshmallow 3.26.1 可编辑安装**下执行；结论是该组合下的运行事实，未在其他 Python 版本或打包安装形态下重复。
- 本文严格限定 3.26.1 的 `Method`/`Function` 绑定实现。上游 marshmallow 4 路线中提到的 `ComputedField`、`marshmallow.experimental.context` 等 API **在本 checkout 中不存在**（本工作区固定为 3.26.1，提交 `7a71dfc`），不能把 4.x 或其他任务变体的行为外推到本代码库。
- P7/P11 揭示的 Nested-实例共享改绑属于“代码当前确实如此运行”的机制事实；它究竟应被视为受支持用法的一部分还是待修缺陷，需要上游 issue/维护者定性，本文不下结论。
- 探针为单线程顺序执行；**并发复用同一 Schema/Nested 字段**时共享 `_serialize_method` 捕获目标与 context dict 的竞态未验证；自定义 `Field` 子类、插件通过 `get_declared_fields`/`on_bind_field` 改写字段的绑定行为不在分析范围内。
- `.binding-analysis/probe.py` 是分析辅助脚本而非仓库测试套件的一部分；其中 P2 的同名遮蔽、P7 的多 Nested 共享等属于刻意构造的边界用例，不代表常见用法。

---

## 7. 实践结论（基于上述证据）

1. **把计算字段理解为“构造期绑定的回调”**：Method 的方法名在 `Schema()` 时解析为该实例的绑定方法，拼错名字会在实例化时失败；Function 持有你传入的 callable。不要在运行期依赖“改类上的方法”影响已实例化 schema 的 Method 目标（捕获的是绑定方法对象；但方法内部查找的属性如 `self.context` 是动态的）。
2. **批量回调按“单个元素”设计**：`dump(many=True)` 时 `obj` 是元素；`load(many=True)` 时 Method/Function 反序列化只拿到字段值。需要整行/整对象上下文时：序列化侧回调本就收到整个元素；反序列化侧应改用自定义 `Field._deserialize(value, attr, data)`，或在 `@pre_load` 中预处理。
3. **对 `None`/dict 元素做防御**：仓库 `UserSchema` 的计算方法已示范 `obj is None → return missing`、`isinstance(obj, dict)` 分支；尤其警惕 `schema.dump(None, many=True)` 会以 `None` 调计算方法且返回 dict。
4. **“只提供输出”的字段不要指望它参与 load**：它自动 `dump_only`；输入中出现同名键时，默认 RAISE 会报 Unknown field，需要透传原始值要用 `unknown=INCLUDE`，需要忽略用 `EXCLUDE`。
5. **上下文用 `schema.context` 字典（3.26.1 唯一内置通道）**：二参 Function 才会收到 context，一参函数不会；不要假设“没传 context 就会报 No context available”——默认是空 dict；若要让框架报错需显式置 `None`，且务必让字段经过正常 Schema 绑定（独立使用的二参 Function 会触发 AttributeError）。注意构造参数 `context=` 有弃用警告，事后赋值 `schema.context = {...}` 是文档示例用法。
6. **复用 Schema 实例是安全的常规用法**（绑定恒定、无 per-call 状态），但：
   - 优先给 `fields.Nested` 传 **Schema 类或 lambda**，不要把同一个 Schema 实例传给多个 Nested 或在 Nested 使用后直接复用原实例——否则可能遇到共享字段捕获目标被副本改绑、context 字典替换后陈旧的问题（P7/P11/P12）；
   - 若必须传实例，避免在 Nested 首次使用后整体替换其 `context` 字典，优先原地更新；
   - 需要跨调用切换上下文时，对顶层字段用整体替换 `schema.context` 可立即生效；对已缓存的 Nested 副本要通过外层 context 原地突变或重建外层 schema。
7. **不要让计算回调在 dump 路径抛 `ValidationError` 期待被聚合成错误字典**：dump 直接抛出；错误收集/行索引只存在于 load/validate 路径。

---

## 附录 A：关键代码位置索引

| 主题 | 位置 |
|---|---|
| 元类收集 `_declared_fields` | `src/marshmallow/schema.py:87-140` |
| 实例化 deepcopy 字段、context 处理 | `src/marshmallow/schema.py:437-489`（deepcopy `:455`；context `:470-477`） |
| 字段初始化与方向分流 | `src/marshmallow/schema.py:1039-1112` |
| `_bind_field` / `on_bind_field` | `src/marshmallow/schema.py:1114-1146` |
| dump 与 `_serialize`（many 递归） | `src/marshmallow/schema.py:578-645` |
| load 与 `_deserialize`（逐行/字段循环/unknown） | `src/marshmallow/schema.py:647-827` |
| `_do_load` 错误汇总与抛出 | `src/marshmallow/schema.py:900-1001` |
| 处理器逐元素/pass_many 分发 | `src/marshmallow/schema.py:1277-1306`（dump 顺序 `:1148-1159`，load 顺序 `:1161-1187`） |
| `Field.serialize/deserialize` | `src/marshmallow/fields.py:322-376` |
| 粘性绑定与 `context` 属性 | `src/marshmallow/fields.py:380-391,438-443` |
| `Field.__deepcopy__`（浅拷贝协议） | `src/marshmallow/fields.py:249-250` |
| `Method`（标志位/捕获/调用） | `src/marshmallow/fields.py:1976-2032` |
| `Function`（arity 闸门/context） | `src/marshmallow/fields.py:2035-2095` |
| `Nested` 惰性 schema 与上下文继承 | `src/marshmallow/fields.py:584-691` |
| `Inferred` 字段缓存绑定 | `src/marshmallow/fields.py:2121-2146` |
| 签名参数计数 | `src/marshmallow/utils.py:335-352` |
| 错误存储与索引包装 | `src/marshmallow/error_store.py:17-25` |
| 上下文文档（含 ContextVar 弃用指引） | `docs/custom_fields.rst:97-135`；`docs/extending/using_context.rst` |
| 共享测试 schema（计算字段 None/dict 防御） | `tests/base.py:173-224` |

## 附录 B：分析复现

```bash
# 仓库自带测试（基线：1238 passed）
.venv/bin/python -m pytest tests/ -q

# 本报告的行为取证探针（P1–P12，输出已存档）
.venv/bin/python .binding-analysis/probe.py | tee .binding-analysis/probe-output.txt
```

探针仅依赖仓库自身的 `marshmallow` 包与标准库；所有 P 编号结论均可在 `.binding-analysis/probe-output.txt` 中找到对应原始输出。
