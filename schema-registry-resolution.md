# 同名 Schema 在跨模块递归嵌套中的注册与引用绑定分析

- 分析对象：`marshmallow` 源码，commit `7a71dfc`（版本 3.26.1），Python 3.12.3
- 相关实现：`src/marshmallow/class_registry.py`、`src/marshmallow/schema.py`、`src/marshmallow/fields.py`
- 证据类型：源码静态阅读 + 在本仓库内以 `PYTHONPATH=src .venv/bin/python` 运行最小复现脚本（直接使用被测代码，不依赖容器）
- 说明：本文把“实际代码可验证的结论”与“只有推断、没有证据的结论”分开标注。凡是标为【实测】的，均在本仓库内跑出过对应输出；标为【缺证据】的，未做验证或无法从仓库内获得证据。

> 约定：下文“短名”指 `Nested("Foo")` 使用的 `Foo`；“限定名”指 `Nested("mod.path.Foo")`；`register` 指 `class Meta: register = ...`。

---

## 1. 结论摘要

同名 Schema 在跨模块递归嵌套中出现绑定差异，本质上由**三个相互独立的“首次”**决定，它们可能指向不同的类：

1. **注册期首次**：类定义时 `SchemaMeta.__init__` 调 `class_registry.register(name, cls)`。短名键采用“按模块去重地追加”，限定名键采用“同键直接替换”。因此同名同类模块重定义时，短名键**保留第一个类**，限定名键**指向最后一个类**【实测】。
2. **解析期首次**：`Nested.schema` 是惰性的，直到第一次访问/序列化才调用 `class_registry.get_class()`。短名在注册表中有多个模块条目时直接抛 `RegistryError`；限定名可绕过歧义【实测】。
3. **绑定期首次**：`Field._bind_to_schema` 用 `self.parent = self.parent or schema` 的“先绑者胜”语义；`Nested._schema` 一旦解析成功即永久缓存。类级字段对象上的 `_schema` 缓存还会通过 `Field.__deepcopy__`（即 `copy.copy`）泄漏到之后创建的每个 Schema 实例【实测】。

三者组合的结果是：**歧义检测只发生在“要被解析的那一刻”，而已经被缓存、或被短名替换策略保留的旧类，可以长期“绕过”后续出现的歧义或重定义**。这是本文最重要的行为边界。

责任划分（详见第 7 节）：

- `class_registry` 只负责“名字 → 类列表”的索引和“多条目即歧义”的判定；**不负责模块内优先、不做缓存、不定义短名替换语义的合理性**。
- `SchemaMeta`/`SchemaOpts` 负责“这个类是否注册、以什么名字注册”（`name`，不是 `__qualname__`）。
- `Nested` 负责解析时机、分支选择与 `_schema` 缓存；实例分支使用 `copy.copy`，因此**不提供隔离**。
- `Field` 的拷贝协议（`__deepcopy__` → `copy.copy`）负责缓存是否跨实例传播；现状是会传播。

---

## 2. 注册表的数据结构与写入语义

`src/marshmallow/class_registry.py:27-69`：

```python
_registry = {}  # type: dict[str, list[SchemaType]]

def register(classname: str, cls: SchemaType) -> None:
    module = cls.__module__
    fullpath = f"{module}.{classname}"
    if classname in _registry and not any(
        each.__module__ == module for each in _registry[classname]
    ):
        _registry[classname].append(cls)
    elif classname not in _registry:
        _registry[classname] = [cls]

    if fullpath not in _registry:
        _registry.setdefault(fullpath, []).append(cls)
    else:
        _registry[fullpath] = [cls]
```

关键语义【实测】：

| 情形 | 短名键 | 限定名键 |
| --- | --- | --- |
| 首次注册 | `[cls]` | `[cls]` |
| 同名、不同模块 | 追加，长度变 2 | 新增一个键 |
| 同名、同模块（重定义） | **不追加、不替换，保留最早那个类** | **整体替换为最新类** |

同模块重定义的实测输出：

```
short entry is first: True        # _registry["ReDef"][0] 仍是第一个类
fullpath now second: String       # _registry["__main__.ReDef"][0] 已是第二个类
short len: 1
```

也就是说，同一模块内重定义后，`Nested("ReDef")` 与 `Nested("__main__.ReDef")` 会解析到**不同版本**的类。【实测】

### 2.1 名字来源与限定名构造

- 注册使用的是 `SchemaMeta.__init__` 传入的 `name`，即类的 `__name__`，**不是 `__qualname__`**。`class_registry.py:53` 直接用 `f"{module}.{classname}"`。
  实测：函数内定义的类 `outer.<locals>.Inner` 注册键为 `"Inner"` 与 `"__main__.Inner"`；两个不同函数里同名的局部类会互相覆盖限定名键，短名保留第一个。【实测】
- `name` 为空字符串时跳过注册（`schema.py:164` 的 `if name and cls.opts.register`）。`type("", (Schema,), ...)` 不产生任何条目【实测】。
- `cls.__module__` 为 `None` 时限定名键是字符串 `"None.Weird2"`——可注册但不具现实意义【实测】；这属于边界行为，没有文档说明，标为【缺证据：是否有意】。
- 基类 `Schema` 自身也会注册，短名 `"Schema"` 已被占用（`marshmallow.schema` 模块）【实测】。用户若定义名为 `Schema` 的类，`Nested("Schema")` 会立刻变成歧义【实测】。

### 2.2 `register=False`

- `SchemaOpts.__init__`（`schema.py:256`）：`self.register = getattr(meta, "register", True)`。
- `SchemaMeta.__init__`（`schema.py:162-166`）：`if name and cls.opts.register: class_registry.register(name, cls)`。
- 未注册的类：短名与限定名都查不到，`Nested("Name")`/`Nested("mod.Name")` 抛 `RegistryError`；但直接传类对象可正常使用【实测】。
- `Meta` 的继承性【实测】：
  - 子类不写 `Meta` 时沿用父类的 `register=False`；
  - 子类写一个空 `class Meta: pass` 会取默认值 `True`（`SchemaOpts` 对继承来的 `Meta` 做 `getattr`，默认 True）。
- 注册之后运行时把 `opts.register` 改回 `False` 不会撤销已有条目【实测】（机制上合理：注册只在类创建时发生）。
- `Schema.from_dict` 生成的类使用 `GeneratedMeta(..., {"register": False})`（`schema.py:527-529`），因此不可按名引用；`from_dict` 生成的类 `__module__` 是 `abc`（继承自 `Schema` 的模块）【实测】。其子类也会因继承 `Meta` 而保持 `register=False`【实测】。

### 2.3 `get_class` 的查询语义

`class_registry.py:82-103`：

- 键不存在 → `RegistryError`（提示“可能需要 import”）。
- 条目数 `>1` 且 `all=False` → `RegistryError("Multiple classes ...")`。
- 条目数 `>1` 且 `all=True` → 返回 `_registry[classname]` **本身（内部列表别名）**。
- 条目数 `==1` 且 `all=True` → 返回**类对象本身**，与类型标注 `list[SchemaType]` 不符。

实测后果：
- 对返回的列表做 `clear()` 会把注册表短名条目清空，之后 `get_class` 抛 `RegistryError`，而限定名键不受影响【实测】。
- 清空后再调用 `get_class`，因 `len(classes)==0` 走到 `return _registry[classname][0]`，抛 `IndexError`【实测】。
- 类型层面的 `all=True` 单条目返回类，属于“实现与标注不一致”，测试中只有省略参数的 mypy 用例（`tests/mypy_test_cases/test_class_registry.py`），**没有覆盖单条目 `all=True`**。

---

## 3. 首次绑定：注册、解析、绑定三个时间点

### 3.1 解析是惰性的

`fields.py:584-639` 的 `Nested.schema` property 在首次访问时才解析：

- 类级字段 `P._declared_fields["i"]._schema` 在类定义后为 `None`；
- `P()` 构造后实例字段的 `_schema` 仍为 `None`；
- 第一次 `dump` 或访问 field.schema 后才变为目标类；
- 类级字段自身在该路径下保持 `None`（因为实例走的是 `copy.deepcopy` 产生的字段副本）【实测】。

解析失败不会被缓存：先访问抛 `RegistryError`，之后定义目标类再访问即可成功【实测】。

### 3.2 解析分支（`fields.py:591-639`）

| `nested` 形态 | 处理 | 是否走注册表 |
| --- | --- | --- |
| 可调用对象（非类） | 每次字段解析调用一次，结果构造新 Schema | 否 |
| `dict` | `Schema.from_dict` | 否 |
| `Schema` 实例 | `copy.copy`，再合并 only/exclude 并 `_init_fields()` | 否 |
| `Schema` 子类 | 直接实例化 | 否 |
| `"self"` | `self.root.__class__`（已废弃，有 DeprecationWarning） | 否 |
| 字符串其他 | `class_registry.get_class(nested, all=False)` | **是** |

实测：
- `Nested("self")` 的 `root` 是**直接包含该字段的 Schema 实例**（在更深层嵌套里不是最外层 Schema）。复用一个 Schema 实例时，副本字段的 `parent`/`root` 仍是源实例（因为 `_bind_to_schema` 的 `or` 语义），于是 `"self"` 解析到源实例的类【实测】。
- 可调用对象每次字段解析调用一次并缓存到该字段；不同 Schema 实例的字段副本各自独立解析（实测 lambda 在每个实例首次访问时各调用一次）。
- `Nested("Schema")` 解析到基类 `Schema` 本身，字段为空【实测】。

### 3.3 缓存的两个层次

1. **字段级 `Nested._schema`**：`fields.py:581` 初始化 `None`，`schema` property 内赋值并复用（`if not self._schema:` 只解析一次）。
2. **类级字段对象 → 实例字段副本**：`Schema.__init__` 做 `copy.deepcopy(self._declared_fields)`（`schema.py:455`），而 `Field.__deepcopy__` 实现为 `copy.copy`（`fields.py:249-250`）。浅拷贝会把 `_schema` 属性一起复制过去。

由此产生两个可复现现象【实测】：

- 若在创建实例前访问了**类级**字段 `SomeSchema._declared_fields["x"].schema`，该缓存会出现在之后所有实例的字段副本上，使多个实例共享同一个嵌套 Schema 对象。
- 若从未访问类级字段，则每个实例的字段副本各自独立解析，彼此不同对象。

```python
class Inner(Schema):
    a = fields.Integer()
class P(Schema):
    i = fields.Nested(Inner)

P._declared_fields["i"].schema          # 触发类级缓存
a, b = P(), P()
a.declared_fields["i"]._schema is b.declared_fields["i"]._schema   # True【实测】
```

这种“类级缓存跨实例共享”还会跨子类传播：子类继承的 `_declared_fields` 指向同一个字段对象，父类类级缓存解析出的类会被子类实例直接复用【实测】。

### 3.4 缓存与注册表变化的关系：绑定结果“冻结”

一旦某字段解析成功，之后注册表怎么变都不影响该字段对象【实测】：

- 已解析的实例字段继续使用旧类；
- 新构造的同一 Schema 类（新字段副本）会重新解析，拿到新类；
- 若在解析之后引入同名类造成歧义，**新建实例仍可通过类级/共享缓存绕过歧义**，而全新定义的引用方会抛 `RegistryError`。

实测（`x1.X` 先解析，随后 `x2.X` 造成短名歧义）：

```
o3 binds: x1          # 新实例因类级缓存直接拿到旧解析结果
fresh -> RegistryError  # 另一个全新定义的引用 Class 抛歧义错误
```

这一结论不依赖任何文档说明，是代码路径的直接结果。

---

## 4. 名称歧义：实际覆盖与缺口

### 4.1 测试覆盖了什么

`tests/test_registry.py` 覆盖【实测运行 10 个用例全部通过】：

- 短名与限定名双条目存在；
- `Meta.register` 对自身与子类覆盖；
- 同名不同模块 → 短名聚合、限定名独立；
- 同名同模块 → 测试**意图**是验证“替换”（注释写 “overriding same class name and same module”），但断言只有长度：短名条目长度保持 1、限定名条目长度保持 1。测试**没有检查短名条目里存的究竟是哪个类**；本文实测发现短名保留旧类、限定名指向新类，因此该测试通过的含义比注释所暗示的要弱得多；
- 两路嵌套（限定名）；
- 短名歧义抛错；
- 限定名绕过歧义。

### 4.2 没有测试/文档覆盖的歧义行为

以下行为均由本文执行代码得到，但仓库中没有对应测试或文档说明：

- 同一模块重定义时短名与限定名的“分裂”【实测】。
- 模块内短名没有“本模块优先”规则：在 `modB` 中写 `Nested("Target")`，若 `Target` 只在 `modA` 存在，会**静默绑定到 `modA.Target`**【实测】。等待多出一个同名类后才抛歧义，而不是稳定选择本模块。
- `register=False` 的类作为递归一方：短名可静默绑定到其他模块同名类；限定名直接 `RegistryError`【实测】。
- 运行时修改 `__module__` 会影响后续短名去重判定（`register` 内部每次调用都读取当前 `cls.__module__`）【实测】。
- `get_class(all=True)` 的别名与单条目返回类型问题（见 2.3）。
- 基类 `Schema` 占用短名 `"Schema"`。

### 4.3 文档已声明的部分

`docs/nesting.rst:258-262` 明确说明：多个同名 Schema 时必须使用限定名。这与代码一致【实测】。文档**没有**说明短名条目的陈旧性、`register=False` 对递归伙伴的影响，也没有说明实例复用的隔离边界。

---

## 5. 递归引用

### 5.1 限定名递归：可用

`tests/test_registry.py:126-158` 的 `ASchema`/`BSchema` 用 `tests.test_registry.X` 双向引用，`test_two_way_nesting` 通过【实测】。跨模块限定名递归（`modA.Shared` ↔ `modB.Shared`）也通过【实测】：

```python
A = type("Shared", (Schema,), {"__module__": "modA",
        "child": fields.Nested("modB.Shared", exclude=("child",))})
B = type("Shared", (Schema,), {"__module__": "modB",
        "child": fields.Nested("modA.Shared", exclude=("child",))})
A().dump(...)  # {'child': {...}}【实测】
```

解析惰性使声明顺序不阻塞；首次访问时两个限定名都已注册。

### 5.2 短名递归：只在“短名唯一”时可用

- 单模块内自引用 `Nested("Node", exclude=("child",))` 正常【实测】；省略 `exclude` 会导致 `RecursionError`【实测】（`docs/nesting.rst:188-190`、`276-277` 已有说明）。
- 两个模块各自定义 `Node` 并用短名自引用：短名列表出现两个模块，解析抛 `RegistryError("Multiple classes with name 'Node'...")`【实测】。此时无法通过短名递归，必须改成限定名。
  值得注意的是：当本模块的同名类是 `register=False`（例如另一个模块的 `Node` 已注册，而本模块的 `Node` 不注册）时，`B` 的短名 `"Node"` 会解析到 `modA.Node`，可能静默构造出**错误的字段集**；若 `modA.Node` 没有 `B` 需要的字段，会出现 `ValueError: Invalid fields ...` 或缺失字段【实测】。若两个同名类都已注册，短名则直接抛歧义错误而不是静默错绑【实测】。
- 同名同类模块局部类（例如测试里多个 `class Foo`）会把短名留在最早那个类上，限定名键指向最新类；此时用短名自引用会绑定到旧类【实测】：

```text
Second's Nested("Dup") resolved to First: True (expected Second: False)
Second dump: {'name': 'a', 'nick': 'n', 'employer': {'name': 'b'}}
```

即同名字段的 `employer` 使用了旧类定义，输出少了 `nick` 字段。这是一个“无异常、结果错误”的场景。

### 5.3 可调用对象递归与实例复用

- `fields.Nested(lambda: UserSchema(exclude=(...)))` 是文档推荐的双向/自引用方式（`docs/nesting.rst:184-197`、`269-278`），每个阶段解析独立构造新 Schema，天然避免短名歧义【实测：lambda 每个字段对象首次访问调用一次】。
- `fields.Nested(schema_instance)` 复用实例：`copy.copy` 后重新 `_init_fields()`。**不提供深隔离**，见第 6 节。

---

## 6. 实例复用：`copy.copy` 的责任边界与污染点

当 `Nested` 收到一个 **Schema 实例**（而不是类或字符串），`fields.py:604-618` 走：

```python
self._schema = copy.copy(nested)
self._schema.context.update(context)
if self.only is not None: ...  # 与实例原 only 取交集
if self.exclude: ...           # 与实例原 exclude 并集
self._schema._init_fields()
```

实测到的共享与污染：

| 对象 | 是否与源实例共享 | 证据 |
| --- | --- | --- |
| `declared_fields` 字典 | 共享（同一 dict 对象） | `s1.declared_fields is shared.declared_fields` → True |
| `declared_fields` 中的 Field 对象 | 共享 | `s1.declared_fields["a"] is shared.declared_fields["a"]` → True |
| `fields` / `load_fields` / `dump_fields` 字典 | 各自新建 | `fields` 字典 `is` → False |
| `fields` 中的 Field 对象 | 与源实例的字段对象相同 | `s1.fields["a"] is shared.fields["a"]` → True |
| `context` dict | 共享，且 `update` 会写入源实例 | `source.context` 出现父 Schema 的 context 键 |
| `error_messages` / `opts` | 共享 | `is` → True |
| `only` / `exclude` | 表面隔离（写在副本上） | 副本 `only`/`exclude` 独立值 |

### 6.1 字段 parent/root 的“先绑者胜”

`fields.py:380-391`：

```python
self.parent = self.parent or schema
self.name = self.name or field_name
self.root = self.root or (self.parent.root if isinstance(self.parent, FieldABC) else self.parent)
```

源实例在构造时已经把字段 `parent`/`root` 绑到自己；副本 `_init_fields()` 再调用 `_bind_to_schema` 时因 `parent` 非空而**不会改绑**。实测：副本的字段 `parent`/`root` 指向**源实例**，而不是副本。影响：

- `Nested("self")` 在复用的实例副本中会解析到源实例的类（同类时通常无害，但子类场景或类被重定义时可能出错）【实测】。
- `Method` 字段在共享 Field 对象上多次绑定时会**后绑者覆盖** `_serialize_method` 的 `__self__`：对共享实例副本，`s2` 构造后 `s1` 的 `Method` 字段实际调用 `s2` 上的绑定方法（实测 id 由 s1 变为 s2）【实测】。这与 `parent` 的“先绑者胜”方向相反，属于两个机制的交错。

### 6.2 实例分支与类分支的功能差异（均为实测）

| 场景 | 传类/字符串（class 分支） | 传实例（instance 分支） |
| --- | --- | --- |
| `many=True` 的 dump | 正常 | 正常（`schema.dump(..., many=schema.many or self.many)`） |
| `many=True` 的 load | 正常 | **失败**：`ValidationError {'i': {'_schema': ['Invalid input type.']}}`（副本 `many=False`，`load` 不再用字段 many） |
| 父 Schema 的点号选项 `only=("i.leaf.v",)` | 正常（目标 Schema 构造后自行展平点号） | **`ValueError: Invalid fields ... ['leaf.v']`**（副本已初始化，点号被当平铺字段名） |
| `Nested(..., only=("leaf.v",))` | 传递点号后构造时展平，正常 | **静默过滤为空并 dump 出 `{'i': {}}`**（与副本已初始化的字段名求交集为空） |
| 父 Schema 的 `load_only=["i.a"]` 传播 | 生效（构造时传入 `load_only`） | 不生效（副本路径根本不传 `load_only`/`dump_only`） |
| `unknown=` 字段参数 | 在 load 时作为 `unknown=` 传给子 Schema | 同（`_load` 中 `unknown=self.unknown`） |

`Nested` docstring 声称“传实例时 `exclude`、`only`、`many` 会被尊重”（`fields.py:515-521`），但上述 many-load 与点号选项两项与该表述存在出入。**这是文档契约与实现表现的差异；是否有意、是否有 issue 记录，仓内无证据**（`docs/` 与 `CHANGELOG.rst` 未见相关说明）【缺证据】。

### 6.3 复用实例的嵌套缓存共享

由于 `declared_fields` 与 Field 对象都共享，复用实例副本内部的 `Nested` 字段的 `_schema` 缓存也共享：`p1` 和 `p2` 两个父 Schema 各自 `copy.copy(shared)` 后，内层 `leaf` 字段仍指向源实例的同一 Field 对象，其 `_schema` 缓存一次解析即被两方共用【实测】。当两方对内层使用不同的 `only`/`exclude` 时，先到者可能决定了后到者的解析结果；某些情况下表现为缺少字段而非报错（例如 `P2` 的 `Nested(shared, only=("leaf.v",))` dump 为 `{'i': {}}`）【实测】。

### 6.4 实际测试中的覆盖情况

- `tests/base.py:313,319,320,327`、`tests/test_fields.py:390`、`tests/test_schema.py:1081,1098,2541,2562,2584` 等确实使用了 `fields.Nested(SomeSchema())`，但这些测试大多是单次使用、不共享实例，也没有断言源实例状态、点号选项、`many` 的 load 行为。
- 因此 6.2 的实例/类分支差异、6.3 的缓存共享，**在现有测试中没有直接覆盖**。

---

## 7. 责任边界（按代码归属）

| 层 | 代码位置 | 负责 | **不负责** |
| --- | --- | --- | --- |
| 注册表 | `class_registry.py:30-103` | 名 → 类列表索引；多条目歧义判定；`all=True` 返回 | 模块内优先；短名陈旧条目的清理；缓存；线程/进程安全 |
| 元类/选项 | `schema.py:162-166, 256` | 由 `name` + `Meta.register` 决定是否注册、注册哪个名字 | 注册名冲突策略；`__qualname__` 区分 |
| `from_dict` | `schema.py:502-530` | 强制 `register=False` | 用户覆盖（`GeneratedMeta` 固定） |
| 引用解析 | `fields.py:585-639` | 惰性解析时机；六类 nested 形态分支；`_schema` 一级缓存 | 解析失败后的重试语义（不缓存失败）；后续注册表变化的重解析 |
| 字段拷贝 | `fields.py:249-250`、`schema.py:455` | 类级字段 → 实例副本（浅拷贝） | `_schema` 缓存不跨实例传播（现状是传播） |
| 实例复用 | `fields.py:604-618` | `copy.copy` + only/exclude 合并 + `_init_fields` | `context` 隔离；declared field 隔离；point 选项；`many` 的 load；`load_only`/`dump_only` 传播 |

一句话：**注册表负责“发现歧义”，不负责“避免歧义”；`Nested` 负责“选类”，不负责“提供正确语义的隔离”；字段拷贝协议负责“缓存传播”，而它选择了传播。**

---

## 8. 哪些是实际代码结论，哪些缺少证据

### 8.1 有直接代码/运行证据（【实测】或源码可定位）

- 短名/限定名两条键的写入规则及其差异（`class_registry.py:57-69`）。
- 同模块重定义后短名保留旧类、限定名指向新类。
- 注册名用 `__name__` 而非 `__qualname__`；空名跳过；基类 `Schema` 占用短名 `"Schema"`。
- `get_class` 单条目 `all=True` 返回类而非列表；多条目返回内部列表别名；清空后 `IndexError`。
- 解析惰性、失败不缓存、成功后永久缓存；类级缓存经 `copy.copy` 泄漏到实例（跨实例共享、跨子类共享）。
- 短名无模块内优先；`register=False` 导致短名可静默绑定他模块同名类、限定名直接报错。
- 限定名双向递归可用；短名递归在唯一名时可用，在跨模块同名时抛歧义错误，在 `register=False` 参与时可能静默错绑。
- `Nested("self")` 的 root 语义；`"self"` 已废弃（有 warning）。
- 实例复用 `copy.copy` 的共享面（declared_fields、Field 对象、context、opts、error_messages）与 `fields` 字典重建。
- `parent` 先绑者胜 vs `Method._serialize_method` 后绑者覆盖。
- 实例分支与类分支在点号 only/exclude、`many` 的 load、`load_only` 传播上的差异。

### 8.2 只有部分证据或没有证据

- **设计意图**：短名“同模块不替换”的陈旧语义是否是刻意选择，仓库内没有测试断言其具体目标类、没有 CHANGELOG、没有文档描述【缺证据：意图】。
- **真实 `importlib.reload`**：本文用 `exec` 到独立模块对象的模拟验证了“短名指向旧类、限定名指向新类”，但没有用真实 `importlib.reload()` 跑过；真实导入缓存/GC 行为未验证。
- **并发**：源码中没有任何锁（在三个模块全文检索 `Lock` 均为 False）【实测事实】；但并发注册/查询的实际竞态结果未测试【缺证据：运行时表现】。
- **不同 Python 版本 / 实现**：全部实测在 CPython 3.12.3 完成，未在 3.9/3.10/3.11 或 PyPy 上验证。
- **动态模块名**：`__module__=None` 能注册但行为无意义；真实动态创建模块（`types.ModuleType`）未系统测试。
- **插件依赖**：`marshmallow-sqlalchemy` 等是否依赖 `_registry` 的内部形态（例如依赖 `all=True` 返回列表）、是否依赖短名陈旧行为，未检查【缺证据】。
- **性能/内存**：`register=False` 文档称“仅当内存关键时关闭”，未做度量【缺证据】。
- **`Nested` docstring 关于实例 `only`/`exclude`/`many` 的承诺**与实测差异的意图归属（文档滞后、实现 bug、还是作者认为差异可接受），仓内无证据。
- **`RegistryError` 在包装容器（`List`/`Dict`/`Tuple`/`Pluck`）中的预期传播契约**：实测可见它从 `List(Nested(...))` 一路抛出，但没有文档或测试定义“应该怎样包装”。
- **测试覆盖缺口**：现有 `tests/test_registry.py` 未断言短名条目内的具体类身份（只断言长度），未覆盖重定义分裂、`register=False` 参与递归、实例跨父污染、点号选项分支差异、`many` load 差异。

---

## 9. 最小复现清单（均在本仓库内可运行）

以下片段只依赖本仓库 `src/`，不含第三方包；`PYTHONPATH=src` 下可复现对应结论。

### 9.1 短名陈旧与限定名替换

```python
from marshmallow import Schema, fields, class_registry

class ReDef(Schema):
    v = fields.Integer()

class ReDef(Schema):          # 同模块重定义
    v = fields.String()

assert class_registry._registry["ReDef"][0]._declared_fields["v"].__class__.__name__ == "Integer"
assert class_registry._registry["__main__.ReDef"][0]._declared_fields["v"].__class__.__name__ == "String"
```

### 9.2 短名无模块内优先

```python
from marshmallow import Schema, fields

A = type("Shared", (Schema,), {"__module__": "modA", "v": fields.Integer()})
B = type("User", (Schema,), {"__module__": "modB", "s": fields.Nested("Shared")})

assert B().declared_fields["s"].schema.__class__ is A      # 静默绑定到 modA
```

### 9.3 类级缓存跨实例 / 绕过后续歧义

```python
from marshmallow import Schema, fields, class_registry
from marshmallow.exceptions import RegistryError

def mk(mod, name, attrs=None):
    a = {"__module__": mod}; a.update(attrs or {})
    return type(name, (Schema,), a)

X1 = mk("x1", "X", {"v": fields.Integer()})

class Ref(Schema):
    n = fields.Nested("X")

_ = Ref._declared_fields["n"].schema       # 触发类级缓存

X2 = mk("x2", "X", {"v": fields.Integer()})  # 短名歧义
assert Ref().declared_fields["n"]._schema.__class__ is X1   # 实例绕过歧义

try:
    mk("fresh", "Fresh", {"n": fields.Nested("X")})().declared_fields["n"].schema
except RegistryError:
    pass                                   # 新引用方抛歧义
```

### 9.4 实例复用：点号 exclude 与 many load

```python
from marshmallow import Schema, fields

class Leaf(Schema):
    v = fields.Integer(); w = fields.Integer()

class Inner(Schema):
    leaf = fields.Nested(Leaf)

shared = Inner()

class PInst(Schema):
    i = fields.Nested(shared)
class PCls(Schema):
    i = fields.Nested(Inner)

# 点号 exclude：类分支正常，实例分支 ValueError
PCls(exclude=("i.leaf.w",)).dump({"i": {"leaf": {"v": 1, "w": 2}}})    # {'i': {'leaf': {'v': 1}}}
# PInst(exclude=("i.leaf.w",)).dump(...)  -> ValueError: Invalid fields ... ['leaf.w']

# many=True 的 load：类分支正常，实例分支失败
class ItemSchema(Schema):
    v = fields.Integer()

item_shared = ItemSchema()

class P2Inst(Schema):
    i = fields.Nested(item_shared, many=True)
class P2Cls(Schema):
    i = fields.Nested(ItemSchema, many=True)

P2Cls().load({"i": [{"v": 1}]})    # {'i': [{'v': 1}]}
# P2Inst().load({"i": [{"v": 1}]}) -> ValidationError {'i': {'_schema': ['Invalid input type.']}}
```

### 9.5 复用实例的 context 污染

```python
import warnings
from marshmallow import Schema, fields

class Inner(Schema):
    a = fields.Integer()

shared = Inner()
shared.context = {"src": True}

class Q(Schema):
    i = fields.Nested(shared)

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    q = Q(context={"parent": 1})

assert q.declared_fields["i"].schema.context is shared.context
assert shared.context == {"src": True, "parent": 1}    # 源实例被写入
```

---

## 10. 给使用者的可操作结论

1. 只要可能存在同名 Schema（含同一模块内重定义、测试内同名局部类、插件重复注册），**一律使用限定名**；短名只适合名字全局唯一的场景。
2. 递归引用优先用 `lambda: Schema(...)`（文档推荐）或限定名；短名自引用在出现同名类的第三方模块时会抛歧义错误，甚至在 `register=False` 组合下静默绑错。
3. 不要在类级 `_declared_fields` 上访问 `Nested.schema`；否则缓存会跨实例/跨子类共享，后续解析不再响应注册表变化。
4. 传 `Schema` 实例给 `Nested` 只在“单次、无点号选项、无 many-load、不关心源实例状态”的场景安全；需要隔离时传类或 lambda。
5. `register=False` 会让该类无法被任何字符串引用（包括递归伙伴的限定名引用）；若必须关闭注册，应确认没有字符串引用路径，否则用 `register=False` 的类只能通过类对象/ lambda 自引用。
6. 不要把 `get_class(..., all=True)` 的返回值当作独立副本修改；多条目时它是注册表内部列表的别名。

---

*本报告只描述当前 checkout 的可观测行为，不代表上游项目对上述行为的认可或意图；标注为【缺证据】的部分需要上游 issue/设计文档或更广的跨版本、跨并发、跨插件验证才能下结论。*
