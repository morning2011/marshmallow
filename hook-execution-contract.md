# Marshmallow 接口钩子执行契约分析
## `pre_load` → `post_load`：各阶段容器形状、原始输入、异常停止位置，以及 `pass_many` × `pass_original` 对调用方结果的影响

- 分析对象：本仓库 checkout 的 **marshmallow 3.26.1**（`pyproject.toml` version = `3.26.1`，HEAD `7a71dfc Bump version and update changelog`，分支 `task/128`）
- 分析方式：直接阅读 `src/marshmallow/` 实际执行代码，并用项目 `.venv`（可编辑安装指向 `src/`）运行独立探针脚本核对每一种形状/异常组合；最后运行 `tests/` 全量测试 **1238 passed**、`tests/test_decorators.py` **38 passed** 作为基线佐证。
- 核心结论先行：
  1. 钩子有**两个正交的"粒度开关"**——装饰器的 `pass_many` 决定钩子属于"整批组"还是"逐对象组"以及它在流水线中的**趟次顺序**；调用 `load(..., many=...)` 的运行时 `many` 决定当前数据的**容器形状**（单个 mapping 还是 list）以及逐对象组是否真正循环。二者不是一回事。
  2. 加载流水线的钩子趟次是**固定倒置**的：`pre_load` 先跑 `pass_many=True`（整批）再跑 `pass_many=False`（逐对象）；`post_load` 同样先跑 `pass_many=True` 再跑 `pass_many=False`（与 dump 方向相反，见 [`schema.py:1170-1171`](src/marshmallow/schema.py#L1170-L1171) 的注释）。
  3. 贯穿 `pre_load` 到 `post_load` 传给 `original_data` 的始终是 `_do_load` 收到的**调用方原始入参对象的同一引用**（不拷贝、不替换为 `processed_data`）；但 `pre_load` 装饰器**不接受** `pass_original`，所以 pre 阶段根本看不到它。
  4. 异常分三条通道：处理器钩子抛出的 `ValidationError` 会**中断整条加载链**并被包装成新的 `ValidationError` 抛出；字段/模式校验错误被 `ErrorStore` **收集聚合**，不立即中断（且有错误时 `post_load` 整段跳过）；任何非 `ValidationError` 异常（`KeyError`/`TypeError`/`AttributeError` 等）**原样裸传播**，不包装、不经过 `handle_error`。
  5. `pass_many` × `pass_original` 四种组合决定钩子被调用的**次数、首参容器形状、是否收到原始数据及其配对粒度**；调用方最终拿到的返回值是 `post_load` 链**最后一个钩子的返回值**（逐对象组会把每个钩子的返回值收集成新 list），框架不做合并或兜底。

---

## 1. 钩子是如何被注册和调度的

### 1.1 装饰器只打标记，不包装函数

[`decorators.py:206-238`](src/marshmallow/decorators.py#L206-L238) 的 `set_hook` 在被装饰函数上挂一个 `__marshmallow_hook__` 属性：

```python
hook_config = function.__marshmallow_hook__   # defaultdict(list)
...
hook_config[tag].append((many, kwargs))      # 例如 tag="post_load", many=True, kwargs={"pass_original": True}
return fn                                     # 函数原样返回，仍是普通实例方法
```

各装饰器注册的配置不同（[`decorators.py`](src/marshmallow/decorators.py)）：

| 装饰器 | 行号 | 接受的开关 | 存入的 `kwargs` |
|---|---|---|---|
| `pre_load` | [`166-181`](src/marshmallow/decorators.py#L166-L181) | 仅 `pass_many` | `{}`（**没有** `pass_original`） |
| `post_load` | [`184-203`](src/marshmallow/decorators.py#L184-L203) | `pass_many`、`pass_original` | `{"pass_original": ...}` |
| `validates_schema` | [`94-125`](src/marshmallow/decorators.py#L94-L125) | `pass_many`、`pass_original`、`skip_on_field_errors` | 三者齐全 |
| `pre_dump` / `post_dump` | [`128-163`](src/marshmallow/decorators.py#L128-L163) | 同 load 对应项 | — |

> 实测：`@pre_load(pass_original=True)` 在**类定义期**就抛 `TypeError: pre_load() got an unexpected keyword argument 'pass_original'`。`pass_original` 只对 `post_load`、`post_dump`、`validates_schema` 有意义。

### 1.2 类创建时解析成 `self._hooks[tag]`

元类 `SchemaMeta.__init__` 调用 [`resolve_hooks`](src/marshmallow/schema.py#L162-L209)：

```python
cls._hooks = cls.resolve_hooks()          # schema.py:166
...
for attr_name in dir(cls):                # schema.py:178 —— dir() 返回按名字排序的列表
    ...
    for tag, config in hook_config.items():
        hooks[tag].extend(
            (attr_name, many, kwargs) for many, kwargs in config
        )                                 # schema.py:205-207
```

因此运行时 `schema._hooks["post_load"]` 是一个三元组列表：

```python
(method_name: str, hook_many: bool, processor_kwargs: dict)
```

探针实测某个含 4 个 `pre_load` 方法的 schema，其存储顺序为：

```text
('a_per_item',      False, {})
('b_per_item2',     False, {})
('m_whole_batch2',  True,  {})
('z_whole_batch',   True,  {})
```

即**同一 tag 内按方法名字典序排列**（这是 `dir()` 排序的实现结果，跨继承体系也按方法名混排）。但文档明确警告"同类型被装饰方法的调用顺序不保证"（[`docs/extending/pre_and_post_processing_methods.rst:175-177`](docs/extending/pre_and_post_processing_methods.rst#L175-L177)），因此**不能把字典序当作契约依赖**；需要确定顺序时应把多步逻辑放进同一个方法。

### 1.3 调度器用"分组选择器"做两趟过滤

加载侧入口 [`_invoke_load_processors`](src/marshmallow/schema.py#L1161-L1187) 固定调用两趟：

```python
# schema.py:1170-1187
# This has to invert the order of the dump processors, so run the pass_many
# processors first.
data = self._invoke_processors(tag, pass_many=True,  data=data, many=many, original_data=..., partial=partial)
return self._invoke_processors(tag, pass_many=False, data=data, many=many, original_data=..., partial=partial)
```

而 [`_invoke_processors`](src/marshmallow/schema.py#L1277-L1306) 内部：

```python
for attr_name, hook_many, processor_kwargs in self._hooks[tag]:
    if hook_many != pass_many:          # pass_many 这里是"本趟分组选择器"
        continue
    processor = getattr(self, attr_name)
    pass_original = processor_kwargs.get("pass_original", False)

    if many and not pass_many:          # 运行时批量 且 当前是"逐对象组"
        if pass_original:
            data = [processor(item, original, many=many, **kwargs)
                    for item, original in zip_longest(data, original_data)]
        else:
            data = [processor(item, many=many, **kwargs) for item in data]
    elif pass_original:                 # 整批组，或运行时单对象
        data = processor(data, original_data, many=many, **kwargs)
    else:
        data = processor(data, many=many, **kwargs)
return data
```

注意这里出现了**两个同名但不同义的 `pass_many`**，是理解全部行为的钥匙：

- 循环变量/形参 `pass_many`（调用 `_invoke_processors(..., pass_many=True/False)` 传入）：**分组选择器**，与钩子注册的 `hook_many` 比较，决定"这一趟跑哪些装饰器配置的钩子"。
- 形参 `many`（来自 `Schema.load(..., many=...)` 与 `self.many` 解析，[`schema.py:930`](src/marshmallow/schema.py#L930)）：**运行时数据形态**，决定分支是"整容器调用一次"还是"逐元素循环"。

一个 `@post_load(pass_many=True)` 钩子永远属于整批组；当它所在的 schema 分别以 `many=False` 和 `many=True` 调用时，它都会被调用一次，只是首参分别是 dict 和 list——钩子内部需要自行根据 `many` 分支（官方测试 [`tests/test_decorators.py:158-209`](tests/test_decorators.py#L158-L209) 正是这种写法）。

---

## 2. 端到端流水线（`pre_load` 到 `post_load`）

[`Schema.load`](src/marshmallow/schema.py#L761-L794) 直接委托 `_do_load(..., postprocess=True)`；[`loads`](src/marshmallow/schema.py#L796-L827) 先 `render_module.loads` 解码 JSON 再调用 `load`，所以下述契约对 `loads` 同样成立。`Schema.validate` 则调用 `_do_load(..., postprocess=False)`（[`schema.py:892-896`](src/marshmallow/schema.py#L892-L896)）。

`_do_load` 的主干（[`schema.py:900-1001`](src/marshmallow/schema.py#L900-L1001)）：

```text
调用方原始入参 D0 (Mapping | Iterable[Mapping])
│  many = self.many if many is None else bool(many)     # schema.py:930
│  original_data 在所有调用中都传 D0（同一个 data 局部变量，从未被重新赋值）
│
├─[A] pre_load 整批组  @pre_load(pass_many=True)         # schema.py:939-943 → 1172
│      每个钩子收到"当前整个容器"，返回值链式替换
│      若抛 ValidationError → 走 P-EXC 分支（见 §7），后续全部跳过
├─[B] pre_load 逐对象组 @pre_load(pass_many=False)      # schema.py:941 → 1180
│      many=True 时对 A 的输出逐元素列表推导；many=False 时调用一次
│      输出 processed_data
│
├─[C] _deserialize(processed_data, many=...)            # schema.py:951-957 → 647
│      字段反序列化 + 未知字段策略；字段错误存入 ErrorStore（不抛出）
│      输出 R：many=False → dict_class()（默认 dict）；many=True → list[dict]
│
├─[D] @validates("field") 字段校验器                     # schema.py:959-961 → 1189
│      错误存入 ErrorStore；many=True 按 idx 索引
│
├─[E] @validates_schema（两趟）                          # schema.py:963-982
│      [E1] pass_many=True 整批组  → 收到整个 R（+ 整个 D0，若 pass_original）
│      [E2] pass_many=False 逐对象组 → many=True 时 zip(R, D0) 逐项配对
│      默认 skip_on_field_errors=True：已有字段错误时跳过（schema.py:964,1250）
│      校验器抛 ValidationError 被 _run_validator 捕获并入库（不中断）
│      errors = error_store.errors                       # schema.py:983
│
├─[F] post_load 整批组 @post_load(pass_many=True)       # schema.py:985-993 → 1172
│      闸门：not errors 且 postprocess=True 且存在钩子   # schema.py:985
│      收到整个 R（+ 整个 D0，若 pass_original）
│      若抛 ValidationError → 走 P-EXC 分支
├─[G] post_load 逐对象组 @post_load(pass_many=False)     # schema.py:987 → 1180
│      many=True 逐元素（po=True 时 zip_longest 配对 D0 元素）
│      输出即最终 result
│
└─[H] 收尾                                                # schema.py:996-1001
       if errors: 构造 ValidationError(errors, data=D0, valid_data=result)
                  → self.handle_error(...) → raise
       否则 return result
```

该阶段划分与官方文档流水线一致（[`docs/extending/pre_and_post_processing_methods.rst:156-166`](docs/extending/pre_and_post_processing_methods.rst#L156-L166)），只是文档把 `@validates_schema` 合并为一步；代码里它同样按 `pass_many=True` 先、`pass_many=False` 后跑两趟。

---

## 3. 各阶段看到的容器形状与原始输入

下文用 `D0` 表示调用方传给 `load` 的原始对象（`loads` 时是 JSON 解码后的对象），用 `R` 表示 `_deserialize` 的产物。

### 3.1 入口与 `many` 的解析（[`schema.py:761-794`](src/marshmallow/schema.py#L761-L794), [`930`](src/marshmallow/schema.py#L930)）

- `many=None` 时取 `self.many`（构造参数或 `Meta.many`，默认 `False`，见 [`schema.py:456`](src/marshmallow/schema.py#L456) 与 SchemaOpts 的 [`schema.py:257`](src/marshmallow/schema.py#L257)）；否则 `bool(many)`（[`schema.py:930`](src/marshmallow/schema.py#L930)）。
- 框架**不会**因为 `many=True` 而把单个 dict 包成 list，也不会因为 `many=False` 而取列表首项——容器形状完全由调用方数据与运行时 `many` 共同决定。
- `is_collection` 显式排除字符串和 Mapping（[`utils.py:62-64`](src/marshmallow/utils.py#L62-L64)），所以 `many=True` 传入字符串或 dict 会在反序列化阶段得到 "Invalid input type." 错误（见 §6 边界）。

### 3.2 阶段 A：`@pre_load(pass_many=True)` —— 看到"未经反序列化的整个容器"

- 调用点：[`schema.py:939-943`](src/marshmallow/schema.py#L939-L943) → [`_invoke_processors` 整批分支](src/marshmallow/schema.py#L1302-L1305)。
- 首参 `data` 的形状：
  - 运行时 `many=False`：就是 `D0` 本身（通常是一个 mapping，例如信封 `{"datum": {...}}`）。
  - 运行时 `many=True`：就是 `D0` 本身（通常是 `list[mapping]`，也可能是其他可迭代对象——此趟直接把原对象传给钩子，尚未消费/复制）。
- `original_data`：虽然 `_invoke_load_processors` 把 `original_data=data` 一路传入，但 `pre_load` 的 `processor_kwargs` 里没有 `pass_original`，[`schema.py:1292`](src/marshmallow/schema.py#L1292) 取到 `False`，所以**pre_load 方法不会收到原始输入第二参数**。对 pre 而言，它的首参就是当前原始/半处理数据。
- 关键字参数：始终收到 `many=<bool>` 与 `partial=<resolved>`（`partial` 默认 `None`，除非构造/调用时指定；探针实测为 `partial=None`）。
- 返回值：每个整批钩子的返回值成为下一个整批钩子的 `data`（链式替换）；整批组的最终返回值作为阶段 B 的输入 `processed_data`。典型用途是拆信封（官方示例 [`decorators.py:38-41`](src/marshmallow/decorators.py#L38-L41)、[`pre_and_post_processing_methods.rst:61-64`](docs/extending/pre_and_post_processing_methods.rst#L61-L64)）。
- 实测顺序（探针 B）：4 个混合配置的 pre 钩子在 `many=True` 下实际执行为 `m_whole_batch2(pm=True) saw list` → `z_whole_batch(pm=True) saw list` → 逐对象组……证明**整批组整体先于逐对象组**，与方法名字典序无关（名为 `a_per_item` 的方法反而最后跑）。

### 3.3 阶段 B：`@pre_load(pass_many=False)`（默认）—— 看到"逐对象的原始 mapping"

- 调用点：[`schema.py:941`](src/marshmallow/schema.py#L941) → [`schema.py:1294-1301`](src/marshmallow/schema.py#L1294-L1301)。
- 输入是阶段 A 的输出：
  - `many=False`：钩子被调用 **1 次**，首参是单个对象（期望为 mapping），签名 `hook(item, many=False, partial=...)`。
  - `many=True`：框架执行列表推导 `[processor(item, many=many, **kwargs) for item in data]`，对容器**每个元素**调用一次；每次首参是一个元素（经过阶段 A 整批处理后的单个 raw mapping）。每个钩子处理完后，列表被**重建**，下一个逐对象钩子看到的是上一个钩子各元素的返回值。
- 同样**没有** `original_data` 第二参数。
- 注意：此分支假定 `data` 在 `many=True` 时是"mapping 的可迭代集合"。若阶段 A（或没有 A 组钩子时的 `D0`）在 `many=True` 下是一个 dict，列表推导会遍历 dict 的**键字符串**，钩子收到的 `item` 是键名而非对象（常见后果是 `TypeError: string indices...` 或静默产生错误结果，见 §7.3）。

### 3.4 阶段 C：`_deserialize` —— 容器从"原始数据"变成"反序列化结果"

[`_deserialize`](src/marshmallow/schema.py#L647-L759)：

- `many=True`（[`678-694`](src/marshmallow/schema.py#L678-L694)）：
  - `not is_collection(data)` → 记录 `["Invalid input type."]`（`index=None`）并返回 `[]`；
  - 否则对 `enumerate(data)` 每个元素递归 `_deserialize(..., many=False, index=idx)`，产出 **`list[dict_class]`**，每个成功元素是一个新的 `dict`（`self.dict_class()`，默认 `dict`），只含已声明字段（及 `unknown=INCLUDE` 时的额外键），键为 `field_obj.attribute or attr_name`（[`schema.py:742`](src/marshmallow/schema.py#L742)）。
- `many=False`（[`695-759`](src/marshmallow/schema.py#L695-L759)）：非 Mapping → 类型错误并返回空 dict；否则逐字段反序列化，产出单个 **dict**。字段错误经 [`_call_and_store`](src/marshmallow/schema.py#L558-L576) 捕获入库，失败字段以 `error.valid_data or missing` 占位，**部分结果仍保留**（探针 C3：`{"foo": "bad", "bar": 5}` 中 `foo` 类型错误，`valid_data == {'bar': 5}`）。

这一阶段是"原始容器"与"反序列化容器"的分水岭：之后 D/E/F/G 看到的 `data` 都是 `R`（新 dict / list[新 dict]），而 `original_data` 仍是 `D0`。

### 3.5 阶段 D：`@validates` 字段校验器

[`_invoke_field_validators`](src/marshmallow/schema.py#L1189-L1233) 直接在 `R` 上按 `field_obj.attribute or field_name` 取值调用；`many=True` 时逐 `idx` 处理并把错误以 `index=(idx if self.opts.index_errors else None)` 入库（默认 `index_errors=True`，[`schema.py:251`](src/marshmallow/schema.py#L251)）。校验器返回 `missing` 时会从 item 中 `pop` 对应键（[`1218-1219`](src/marshmallow/schema.py#L1218-L1219)）。此阶段不是题目重点，但它决定了进入 E/F 时的错误状态。

### 3.6 阶段 E：`@validates_schema` —— 同时拿到 `R` 与 `D0` 的两趟校验

[`_do_load:963-982`](src/marshmallow/schema.py#L963-L982) 先以 `pass_many=True`、再以 `pass_many=False` 调用 [`_invoke_schema_validators`](src/marshmallow/schema.py#L1235-L1275)，两次传入的都是 `data=result(R)`、`original_data=data(D0)`。

- `field_errors = bool(error_store.errors)` 在两趟**之前**只计算一次（[`964`](src/marshmallow/schema.py#L964)），反映 C/D 阶段的字段错误；`skip_on_field_errors=True`（默认）的校验器在字段错误存在时被跳过（[`1250-1251`](src/marshmallow/schema.py#L1250-L1251)）。E1 加入的 schema 错误不会反过来改变 E2 的跳过判断。
- 调用形态（[`1254-1275`](src/marshmallow/schema.py#L1254-L1275)，经 [`_run_validator`](src/marshmallow/schema.py#L829-L866)）：
  - `pass_many=True` 组：无论运行时 `many` 为何，**一次**调用，首参为整个 `R`（dict 或 list）；`pass_original=True` 时第二参为整个 `D0`。
  - `pass_many=False` 组且运行时 `many=True`：`for idx, (item, orig) in enumerate(zip(data, original_data))` —— 注意这里用的是普通 **`zip`**（短者截断），`item` 是 `R` 中单个反序列化 dict，`orig` 是 `D0` 中**同位置的原始元素**；`_run_validator` 捕获 `ValidationError` 后以 `index=idx` 入库（[`866`](src/marshmallow/schema.py#L866)）。
  - `pass_many=False` 且 `many=False`：一次调用，`data=R`、`original_data=D0`。
- 校验器的返回值被忽略（不参与数据变换），它只能通过抛 `ValidationError` 或（通常不建议）修改传入 dict 产生影响。

官方参数化测试精确锁定了形状（[`tests/test_decorators.py:453-482`](tests/test_decorators.py#L453-L482)，嵌套 schema `many=True`）：

```text
pass_many=True,  pass_original=True → data == [{"foo": 1}]            (反序列化后、未声明的 bar 被排除)
                                     original_data == [{"foo": 1, "bar": 2}]  (原始)
pass_many=False, pass_original=True → data == {"foo": 1}
                                     original_data == {"foo": 1, "bar": 2}
```

### 3.7 阶段 F：`@post_load(pass_many=True)` —— 反序列化结果的整批处理（先于逐对象 post）

- 闸门条件（[`schema.py:985`](src/marshmallow/schema.py#L985)）：`not errors`（C/D/E 无任何错误）**且** `postprocess=True`（即 `load()`；`validate()` 传 `False`）**且**存在 POST_LOAD 钩子。任一不满足，整个 post 阶段不执行。
- 首参是 `R`：`many=False` 时为单个结果 dict；`many=True` 时为**整个结果 list**（此时逐对象 post 组尚未运行，所以看到的是字段反序列化产物，**不是**其他 post 钩子构造的模型对象）。
- `pass_original=True` 时第二参是 `D0` 整体（dict 或 list，调用方原始引用）。
- 返回值链式进入阶段 G。

### 3.8 阶段 G：`@post_load(pass_many=False)`（默认）—— 逐对象反序列化结果，通常在此构造领域对象

- 调用点 [`schema.py:987-993`](src/marshmallow/schema.py#L987-L993) → [`1294-1301`](src/marshmallow/schema.py#L1294-L1301)。
- `many=False`：一次 `hook(item, many=False, partial=...)`；`po=True` 时为 `hook(item, D0, many=False, ...)`。
- `many=True`：对阶段 F 的输出逐元素推导；`po=True` 时用 **`zip_longest(data, original_data)`** 把每个结果 item 与 `D0` 的同位置原始元素配对（[`1296-1299`](src/marshmallow/schema.py#L1296-L1299)）。
- 这是 `load()` 成功返回前的最后一环：其输出经 `_do_load` 的 `result` 返回（[`schema.py:1001`](src/marshmallow/schema.py#L1001)）。经典用法 `return Model(**data)`（[`pre_and_post_processing_methods.rst:71-73`](docs/extending/pre_and_post_processing_methods.rst#L71-L73)）使调用方拿到模型实例；探针 D1 实测：单条返回 `User({'name': 'Ada'})`，批量返回 `[User(...), User(...)]`。

---

## 4. 容器形状 × 原始输入矩阵（探针实测）

下列矩阵由临时探针脚本（项目 `.venv` 中以可编辑模式指向本仓 `src/` 的 marshmallow 3.26.1）实际运行得到（探针已删除，关键输出摘录于下文与 §6/§8；矩阵中 schema 声明 `foo = fields.Raw()` 且 `unknown="include"`，故字段内容近似，但**类型/次数/引用关系**是框架行为）。

### 4.1 `post_load` 四种装饰器组合 × 两种运行时 `many`

| 装饰器配置 | 运行时 `many` | 钩子调用次数 | 首参 `data` 形状 | `pass_original=True` 时第二参 | 实测调用记录 |
|---|---|---|---|---|---|
| `pass_many=False, pass_original=False`（默认 `@post_load`） | `False` | 1 | `dict`（反序列化结果） | — | `data=dict {'foo':1,'extra':'raw-single'} many=False partial=None` |
| 同上 | `True` | N（每元素 1 次） | 每个 `dict` item | — | 两次调用分别收到 `{'foo':1,...raw-a}`、`{'foo':2,...raw-b}`，`many=True` |
| `pass_many=False, pass_original=True` | `False` | 1 | `dict`（结果） | `dict` = 原始入参（内容/引用一致） | `data=dict ...` / `original=dict {'foo':1,'extra':'raw-single'}` |
| 同上 | `True` | N | 每个结果 `dict` item | 与 item **同位置的原始元素 dict**（`zip_longest`） | `(结果item, 原始item-a)`、`(结果item, 原始item-b)` |
| `pass_many=True, pass_original=False` | `False` | 1 | **整个** `dict` | — | `data=dict {'foo':1,...}` |
| 同上 | `True` | 1 | **整个** `list[dict]` | — | `data=list [{'foo':1,...a},{'foo':2,...b}]` |
| `pass_many=True, pass_original=True` | `False` | 1 | 整个结果 `dict` | 整个原始 `dict`（同一引用） | `data=dict ...` / `original=dict ...` |
| 同上 | `True` | 1 | 整个结果 `list` | 整个原始 `list`（同一引用） | `data=list [...]` / `original=list [...]` |

### 4.2 `pre_load`（只有 `pass_many` 一个开关）

| 装饰器 | 运行时 `many=False` | 运行时 `many=True` |
|---|---|---|
| `@pre_load`（`pm=False`） | 调用 1 次，收到单个原始 mapping | 每元素调用 1 次，每次收到一个原始 mapping |
| `@pre_load(pass_many=True)` | 调用 1 次，收到**整个原始容器**（dict） | 调用 1 次，收到**整个原始容器**（list） |

且 `@pre_load(pass_original=True)` 在类定义期即 `TypeError`（§1.1）。

### 4.3 引用同一性与"原始数据"的真实语义

探针 D5 验证：调用方传入 `raw_batch = [{"foo": 1}]`；一个 `pre_load(pass_many=True)` 钩子**原地**给 `data[0]` 加键后原样返回；随后 `@post_load(pass_original=True)` 在逐对象配对中读到了该注入键；`load` 返回后调用方的 `raw_batch` 也已被原地修改：

```text
raw_batch after load: [{'foo': 1, 'injected_by_pre': 'yes'}]
caller result      : [{'foo': 1, 'injected_by_pre': 'yes', 'saw_pre_mutation_via_original': 'yes'}]
```

即：`original_data` 是**原始容器/对象的引用，不是快照、不做深拷贝**。框架自身不修改它，但前置钩子若原地修改了原始对象，后续 `pass_original` 看到的是修改后的内容。

---

## 5. `pass_many` 与 `pass_original` 组合如何影响调用方结果

### 5.1 两个开关各自改变什么

- **`pass_many`（装饰器参数）**：决定钩子注册进哪一组（`hook_many` 元组位），从而决定
  1. 调度趟次（加载时整批组在**前**、逐对象组在**后**，两趟之间数据链式流动）；
  2. 在给定运行时 `many` 下，钩子是"一次拿到整个容器"还是"被框架逐元素调用"；
  3. 它的返回值是替换**整个容器**还是（逐对象路径）被收集进**新 list 的一个元素**。
- **`pass_original`（仅 `post_load`/`post_dump`/`validates_schema`）**：不改变调度粒度与返回值机制，只改变**调用签名**——额外把"原始数据"作为第二个**位置参数**传入；在逐对象 + `many=True` 路径下，它把配对从"只有当前 item"变成"`(当前结果 item, 同位置原始 item)`"（processor 用 `zip_longest`，schema validator 用 `zip`）。

二者正交，因此有 §4.1 的八种组合。

### 5.2 调用方返回值由"链尾钩子"决定，框架不合并

`load()` 成功时返回 `_do_load` 的 `result`，而 post 链的赋值是（[`schema.py:987`](src/marshmallow/schema.py#L987)）：

```python
result = self._invoke_load_processors(POST_LOAD, result, many=many, original_data=data, partial=partial)
```

- `_invoke_processors` 中每个钩子的返回值都**整体替换** `data`（整批分支 `data = processor(data, ...)`；逐对象分支 `data = [processor(item, ...) for item in data]`）。因此同一组内后一个钩子吃前一个钩子的返回值，**链上最后一个匹配钩子的返回值就是调用方结果**；不存在"原始数据 + 处理结果"的自动合并。
- 逐对象路径下，即使钩子习惯性 `item["x"]=...; return item`（原地修改），框架重建的也是一个**新 list**，元素是各钩子返回的对象；若某钩子返回 `None`，对应位置就是 `None`。回归测试 [`tests/test_decorators.py:97-127`](tests/test_decorators.py#L97-L127) 锁定：单条 `@post_load` 返回 `None` 时 `schema.load({...}) is None`。
- 若没有任何 `post_load` 钩子（或走 `validate` 的 `postprocess=False`），返回的就是 `_deserialize` 的 `R`（dict / list[dict]）。
- 探针 D1 展示最常见的结果形态切换：`@post_load` 里 `return User(**data)` 使 `load` 单条返回 `User` 实例、批量返回 `list[User]`——"接口钩子逐对象处理请求"正是通过默认 `pm=False` 组实现的，调用方无需自己写循环。

### 5.3 分组顺序造成的"跨组形状契约"（组合使用时最易踩坑）

加载方向上 **`pm=True` 的 post 钩子先于 `pm=False` 的 post 钩子执行**（§2 流程图 F→G）。这意味着：

- `@post_load(pass_many=True)` 看到的是**反序列化后的 dict/list[dict]**，此时逐对象 `@post_load` 里的模型构造（如 `make_object`）**尚未发生**；它不能依赖"其他 post 钩子已经把 dict 变成对象"。
- `pm=True` 组钩子若把顶层形状改成非"mapping 序列"（例如包成信封 `{"rows": [...]}`），随后 `pm=False` 逐对象组的列表推导会遍历该 dict 的**键**。探针 E5 实测：

  ```text
  @post_load(pass_many=True) def envelope(...): return {"rows": data}
  @post_load                       def each(self, item, **kw): return item
  load([{"v":1},{"v":2}], many=True)  →  调用方得到  ['rows']      # 静默错误结果，无异常
  ```

  这不是框架 bug，而是两组之间的隐式形状契约：**后一趟逐对象组要求前一趟输出在 `many=True` 时是"元素可被逐个处理的序列"**。
- 官方信封模式之所以正确，是因为它把"改变顶层形状"的操作放在了**方向对称的两端**：加载时由最前面的 `@pre_load(pass_many=True) unwrap_envelope` 把信封拆成内层 list/dict（[`pre_and_post_processing_methods.rst:61-73`](docs/extending/pre_and_post_processing_methods.rst#L61-L73)），而包装信封的 `@post_dump(pass_many=True)` 在 dump 流水线里是**最后**一趟（dump 顺序为 pm=False 先、pm=True 后，[`schema.py:1148-1159`](src/marshmallow/schema.py#L1148-L1159)）。不要在 `post_load(pass_many=True)` 里模仿 post_dump 的"最终包装"。

### 5.4 `pass_original` 的配对语义与基数变化错位（关键边界）

`pass_original=True` 让钩子能访问"schema 未声明而被排除的原始字段"（典型如 [`docs/upgrading.rst:540-559`](docs/upgrading.rst#L540-L559) 的 `width`）。但逐对象配对是**按位置**把"当前结果序列"与"**未经 pre_load 变换的原始 `D0`**"配对，而不是与"经过 pre_load 处理后的序列"配对。

探针 F 构造了 `pre_load(pass_many=True)` 过滤掉中间项（原始 3 条 → 进入反序列化 2 条），再用 `@post_load(pass_many=False, pass_original=True)` 配对，实测：

```text
raw input ids      : [1, 2, 3]
post pairs (new_id, paired_original_id): [(1, 1), (3, 2), ('ITEM_NOT_DICT', None, 'orig=', {'id': 3})]
load returned      : [{'id': 1, 'raw_id_via_pair': 1},
                      {'id': 3, 'raw_id_via_pair': 2},
                      None]
```

暴露了两层契约细节：

1. **错位**：结果中 `id=3` 的对象被配上了原始 `id=2` 的项（因为配对基准是原始 `D0` 的位置，而 pre 过滤改变了基数/顺序）。
2. **`zip_longest` 补尾调用**：processor 路径用 `zip_longest(data, original_data)`（[`schema.py:1298`](src/marshmallow/schema.py#L1298)，`fillvalue=None`）。当结果序列比原始序列短，会多出 `item=None` 的一次钩子调用（上例第 3 次）；用户钩子若直接 `data.get(...)` 会抛 `AttributeError`（探针首次运行即如此，且该异常**原样穿透**）。反之结果序列更长时，多出的调用 `original=None`。
3. 对照：`@validates_schema(pass_many=False, pass_original=True)` 的批量配对用的是普通 `zip`（[`schema.py:1255`](src/marshmallow/schema.py#L1255)），长度不一致时**静默截断**，不会产生 `None` 尾调用。

**实践含义**：`pm=False + po=True` 的逐对象原始数据配对，要求 `pre_load` 保持与原始输入**相同的元素数量和顺序**（只做字段级清洗/改名）；若 pre_load 要过滤/重排/展开批次，应改用 `pm=True + po=True` 在整批层面自行 `zip` 两个容器，或在 pre_load 阶段就完成需要原始字段的关联。常规"拆信封 + 字段清洗"不改变基数，配对安全。

### 5.5 签名契约

`pass_original=True` 时框架按**两个位置参数**调用（`processor(data, original_data, many=..., partial=...)`）。若方法只声明 `(self, data, **kwargs)` 而缺少接收第二位置参的形参，调用期抛原生 `TypeError`（探针 G 实测 `G.bad_sig() takes 2 positional arguments but 3 were given`，`isinstance(..., ValidationError) == False`）。正确签名形如 `def hook(self, data, original_data, many, partial, **kwargs)` 或 `def hook(self, data, original_data, **kwargs)`。

### 5.6 `validates_schema` 上的组合：语义相同，但错误处理不同

`validates_schema` 支持同样的 `pass_many`/`pass_original`，容器形状矩阵与 §4 一致；差异在于它的返回值被忽略、抛错被 [`_run_validator`](src/marshmallow/schema.py#L829-L866) 捕获进 `ErrorStore`：

- `pm=False` + `many=True` 时每个 item 的校验错误带整数下标（默认 `index_errors=True`），最终错误结构为 `{0: {"_schema": [...]}, 1: {...}}`；探针 C6 中对 `[{"foo":1},{"foo":2},{"foo":3}]` 校验，`foo==2` 抛错，最终 `e.messages == {1: {'_schema': ['item-2-schema-bad']}}`，且三个元素都被校验（`[1,2,3]`），流水线不因单项校验失败而中止。
- `pm=True` 的批量校验错误不带下标，落在顶层 `_schema`（或自定义键）。
- `skip_on_field_errors` 闸门见 §3.6。

---

## 6. 异常后的停止位置

### 6.1 三条异常通道

| 通道 | 触发点 | 捕获位置 | 处理方式 | 是否中断后续阶段 |
|---|---|---|---|---|
| **P-处理器 ValidationError** | `pre_load`/`post_load` 钩子内 `raise ValidationError` | `_do_load` 的 `except ValidationError`（[`944`](src/marshmallow/schema.py#L944)、[`994`](src/marshmallow/schema.py#L994)） | `err.normalized_messages()` 赋给 `errors`；pre 分支显式 `result=None`；最后统一包装成新 `ValidationError` 并经 `handle_error` 抛出 | **是**：pre 出错跳过 C/D/E/F/G；post 出错中止 post 链且不再有返回 |
| **V-校验/反序列化错误** | 字段反序列化、`@validates`、`@validates_schema` 抛 `ValidationError` | [`_call_and_store:571`](src/marshmallow/schema.py#L571)、[`_run_validator:846`](src/marshmallow/schema.py#L846) | 写入 `ErrorStore` 并合并（[`error_store.py:17-60`](src/marshmallow/error_store.py#L17-L60)） | **否（收集继续）**；但最终 `errors` 非空时 post_load 闸门关闭（[`985`](src/marshmallow/schema.py#L985)），末尾统一抛出聚合错误 |
| **X-非 ValidationError** | 任何钩子/校验器中 `KeyError`、`TypeError`、`AttributeError`、自定义异常等 | 无（上述 `except` 只匹配 `ValidationError`） | 沿调用栈**原样传播** | **立即中止整个 `load`**；不包装、不调用 `handle_error` |

### 6.2 停止位置矩阵（"异常后停在哪里"）

| 异常发生位置 | 异常类型 | 钩子链内后续钩子 | 反序列化/字段/模式校验 | 后续 post 组 | 调用方收到 |
|---|---|---|---|---|---|
| A `pre_load(pm=True)` 某钩子 | `ValidationError` | 本趟剩余钩子不执行；B 组整趟不执行（探针 E1：`pm=False pre calls: []`） | 全部跳过 | 跳过 | 包装后的 `ValidationError`；`.data is D0`；`.valid_data is None` |
| B `pre_load(pm=False)` 批量中第 k 个元素 | `ValidationError` | 列表推导在第 k 项中断，k 之后元素不处理（探针 E2：处理值 `[1,2]`，第 3 项未进入） | 跳过 | 跳过 | 包装后的 `ValidationError`；错误消息**不带位置下标**（见 §6.4） |
| B 单条 pre 钩子 | `ValidationError` | 同组后续钩子不执行 | 跳过 | 跳过 | 同上 |
| C 字段反序列化 / D 字段校验 | `ValidationError` | —（C/D 内部逐字段收集） | E 仍运行（受 `skip_on_field_errors` 约束） | **跳过**（`not errors` 闸门） | 聚合 `ValidationError`；`.valid_data=R`（部分结果，探针 C3 `{'bar': 5}`） |
| E `validates_schema` 单项 | `ValidationError` | 同校验器后续项、其他校验器继续（被捕获入库） | — | 若累计有错误则跳过 | 聚合错误（批量带索引）；`.valid_data=R` |
| F `post_load(pm=True)` 某钩子 | `ValidationError` | 本趟剩余钩子不执行；G 组整趟不执行（探针 E3：`pm=False post calls: []`） | 已完成 | G 跳过 | 包装后的 `ValidationError`；`.valid_data=R`（含此前 post 钩子的原地修改，探针 E3 见 `[{'v':1,'a_touched':True}]`） |
| G `post_load(pm=False)` 批量中某元素 | `ValidationError` | 推导中断，后续元素不处理 | 已完成 | — | 包装后的 `ValidationError`；消息不带下标；`.valid_data` 为进入 post 链前的 `R`（已完成的前序钩子原地修改可见，探针 C2：`{'foo':42,'marker':'before-fail','mutated_by_first':True}`） |
| 任意钩子/校验器 | 非 `ValidationError`（X 通道） | 立即中断 | 视发生点 | 跳过 | **原始异常类型**直接抛出（探针 C5/E4/G：`KeyError`/`TypeError` 均 `isinstance ValidationError == False`） |

补充：末尾统一抛出前会调用用户可覆盖的 [`handle_error`](src/marshmallow/schema.py#L534-L546)（[`schema.py:998`](src/marshmallow/schema.py#L998)，默认空实现）。探针 E1 用子类记录到 `handle_error` 被以最终包装异常、`data=D0`、`many=True` 调用。若自定义 `handle_error` 自身抛异常，则该异常取代 `ValidationError` 传播。

### 6.3 `ValidationError` 消息的规范化与外层包装

处理器钩子抛出的 `ValidationError` 经 [`normalized_messages`](src/marshmallow/exceptions.py#L45-L48) 转换：

```python
def normalized_messages(self):
    if self.field_name == SCHEMA and isinstance(self.messages, dict):
        return self.messages                 # dict 消息 + 默认 _schema → 键原样成为顶层错误键
    return {self.field_name: self.messages} # 否则包一层 {field_name: messages}
```

随后 `_do_load` **新建**一个 `ValidationError(errors, data=D0, valid_data=result)`（[`schema.py:997`](src/marshmallow/schema.py#L997)），未传 `field_name`，故外层异常对象的 `.field_name` 是默认的 `"_schema"`，但 `.messages` 是规范化后的结构。实测对照：

| 钩子抛出方式 | 调用方捕获到的 `exc.messages` |
|---|---|
| `ValidationError("whole-batch-boom")`（默认 `_schema`） | `{'_schema': ['whole-batch-boom']}`（探针 E1） |
| `ValidationError("item2-boom", "v")`（逐对象 pre，批量第 2 项） | `{'v': ['item2-boom']}` —— **无 `{1: ...}` 下标**（探针 E2） |
| `ValidationError({"pre": ["boom-pre"]}, field_name="pre_field")` | `{'pre_field': {'pre': ['boom-pre']}}`（探针 C1） |
| `ValidationError({"batch": ["b-boom"]})`（dict + 默认 `_schema`） | `{'batch': ['b-boom']}`（探针 E3） |
| `ValidationError({"foo": "error"})`（单 pre/post） | `{'foo': 'error'}`（官方测试 [`tests/test_decorators.py:807-817`](tests/test_decorators.py#L807-L817)） |
| `ValidationError({"foo": "error"}, "nested_field")` | `{'nested_field': {'foo': 'error'}}`（[`821-832`](tests/test_decorators.py#L821-L832)） |

因此调用方应依赖 `exc.messages`（或 `exc.messages_dict`）而非外层 `exc.field_name`。

### 6.4 为什么处理器批量错误不带索引，而 schema 校验错误带索引

- 处理器（pre/post）路径的列表推导 [`schema.py:1296-1301`](src/marshmallow/schema.py#L1296-L1301) **没有 try/except、也不传 index**：钩子抛出的 `ValidationError` 直接冒泡到 `_do_load` 的外层 `except`，按 §6.3 规范化为普通键值错误。定位具体出错元素需要钩子自己在消息里带上下标/标识，或改用 `validates_schema`。
- 模式校验路径经 `_run_validator(..., index=idx)`（[`schema.py:1256-1264`](src/marshmallow/schema.py#L1256-L1264)），在 [`error_store.store_error(..., index=index)`](src/marshmallow/error_store.py#L17-L25) 中把消息包成 `{idx: {field: msgs}}`，并由 `merge_errors` 深度合并。

### 6.5 `validate()` 入口的差异

[`Schema.validate`](src/marshmallow/schema.py#L868-L896) 捕获 `_do_load` 抛出的 `ValidationError` 并**返回 `exc.messages` 字典**（成功返回 `{}`），不向调用方抛异常。实测确认：`validate()` **仍会运行 `pre_load`**（pre 块不受 `postprocess` 控制），但**不运行 `post_load`**：

```text
validate({"x":1}) -> {} ; calls after validate: [('pre', {'x': 1})]
load({"x":1})     ; calls after load:     [('pre', ...), ('post', ...)]
```

因此通过 `validate` 校验时，pre_load 钩子中的 `ValidationError` 会变成返回的错误字典；post_load 中的副作用/对象构造在 `validate` 路径下完全不发生。

---

## 7. 给钩子作者的执行契约清单

1. **选对粒度开关**：要逐对象做字段清洗/构造对象，用默认 `@pre_load`/`@post_load`（`pass_many=False`），框架自动处理 `many` 循环；要拆/装信封、批量归一化、跨条目校验或一次性改写整个集合，用 `pass_many=True`，并在方法内根据 `many` 分支处理 dict 与 list 两种形状。
2. **记住加载方向的趟次顺序**：`pre_load` 是"整批组 → 逐对象组"，`post_load` 也是"整批组 → 逐对象组"。需要"先整批拆信封、再逐对象清洗"是天然支持的；但不要指望 `post_load(pass_many=True)` 能看到逐对象 post 构造出的模型。
3. **跨组保持形状兼容**：前一趟的返回必须是后一趟逐对象组可迭代的"mapping 序列"（`many=True` 时）。改变顶层形状（如包信封）应放在 `pre_load(pass_many=True)`（最前）或 dump 侧的 `post_dump(pass_many=True)`（最后）。
4. **需要原始字段时用 `pass_original=True`**（仅 `post_load`/`validates_schema`/`post_dump`），并按两位置参签名；默认 `pm=False` 批量下拿到的是同位置原始元素，`pm=True` 下拿到整个原始容器。
5. **保持基数与顺序**：若使用 `pm=False + pass_original=True` 的逐项配对，不要让 `pre_load` 过滤/重排/展开批次；否则会按原始位置错位，且 `zip_longest` 可能产生 `None` 尾调用。需要变换基数又要对照原始数据时，用 `pm=True + po=True` 整批自行配对。
6. **预期内的业务校验失败一律 `raise ValidationError(...)`**：它会被规范成错误字典并走 `handle_error`；不要在钩子中让 `KeyError`/`TypeError` 等逃逸——那会以原始异常类型中断，调用方无法用 `except ValidationError` 统一处理。
7. **不要依赖同 tag 多个钩子的相对顺序**（当前版本虽按方法名字典序执行，但非公开契约）；有先后依赖就合并到一个方法内显式分步。
8. **`post_load` 只在零错误时运行**：字段/schema 校验失败时 post_load 被整体跳过；不要把关键的数据修正放在 post_load 并期望错误输入也执行。
9. **返回值即结果**：钩子必须 `return` 处理后的数据；逐对象钩子返回 `None` 会使结果对应位置为 `None`；整批钩子可以改变顶层形状，但要清楚下一趟的消费方式。
10. **`original_data` 不是快照**：它是调用方对象的同一引用；若担心副作用，钩子内自行拷贝。

---

## 8. 验证记录

- 静态阅读：`src/marshmallow/decorators.py`（全部钩子装饰器与 `set_hook`）、`src/marshmallow/schema.py`（`load`/`loads`/`validate`/`_do_load`/`_deserialize`/`_invoke_load_processors`/`_invoke_processors`/`_invoke_schema_validators`/`_run_validator`/`handle_error`/`resolve_hooks`）、`src/marshmallow/error_store.py`、`src/marshmallow/exceptions.py`、`src/marshmallow/utils.py`，以及 `docs/extending/pre_and_post_processing_methods.rst`、`docs/upgrading.rst` 相关章节与 `tests/test_decorators.py`。
- 动态探针（项目 `.venv/bin/python`，marshmallow 以可编辑模式指向本仓 `src/`）：
  - `.hook_probe/probe.py`：§4 形状矩阵、pre 顺序与 `pass_original` TypeError、C1-C6 异常属性/停止、D1-D5 调用方结果与引用语义；全部输出与本报告引用一致。
  - `.hook_probe/probe2.py`：E1-E5 批量异常索引/跨组停止/裸异常/跨组形状陷阱。
  - `.hook_probe/probe3.py`：F 基数变化导致的配对错位与 `zip_longest` 尾调用、G 签名不匹配的原生 `TypeError`。
- 测试基线：`.venv/bin/python -m pytest tests/test_decorators.py -q` → **38 passed**；`.venv/bin/python -m pytest tests/ -q` → **1238 passed**（分析过程未修改 `src/` 与 `tests/` 任何文件；上述探针为临时脚手架，放在工作区 `.hook_probe/` 下，取证完成后已整体删除，工作区仅新增本报告文件）。

---

## 附录：关键代码索引

| 主题 | 位置 |
|---|---|
| `pre_load` 装饰器（仅 `pass_many`） | [`src/marshmallow/decorators.py:166-181`](src/marshmallow/decorators.py#L166-L181) |
| `post_load` 装饰器（`pass_many`+`pass_original`） | [`src/marshmallow/decorators.py:184-203`](src/marshmallow/decorators.py#L184-L203) |
| `validates_schema` 装饰器 | [`src/marshmallow/decorators.py:94-125`](src/marshmallow/decorators.py#L94-L125) |
| 钩子标记存储 `__marshmallow_hook__` | [`src/marshmallow/decorators.py:206-238`](src/marshmallow/decorators.py#L206-L238) |
| 钩子解析（`dir()` 顺序、三元组结构） | [`src/marshmallow/schema.py:162-209`](src/marshmallow/schema.py#L162-L209) |
| `Schema.load` / `loads` / `validate` | [`schema.py:761-827`](src/marshmallow/schema.py#L761-L827) / [`868-896`](src/marshmallow/schema.py#L868-L896) |
| 加载主干 `_do_load`（pre/校验/post/异常收尾） | [`src/marshmallow/schema.py:900-1001`](src/marshmallow/schema.py#L900-L1001) |
| `_deserialize` 容器形状与类型错误 | [`src/marshmallow/schema.py:647-759`](src/marshmallow/schema.py#L647-L759) |
| 加载处理器两趟调度（pm=True 先） | [`src/marshmallow/schema.py:1161-1187`](src/marshmallow/schema.py#L1161-L1187) |
| 通用处理器分发（循环 / `zip_longest` / `pass_original`） | [`src/marshmallow/schema.py:1277-1306`](src/marshmallow/schema.py#L1277-L1306) |
| schema 校验器分发与逐项配对/跳过 | [`src/marshmallow/schema.py:1235-1275`](src/marshmallow/schema.py#L1235-L1275) |
| `_run_validator`（ValidationError 入库 + index） | [`src/marshmallow/schema.py:829-866`](src/marshmallow/schema.py#L829-L866) |
| 字段校验器 | [`src/marshmallow/schema.py:1189-1233`](src/marshmallow/schema.py#L1189-L1233) |
| `handle_error` 钩子 | [`src/marshmallow/schema.py:534-546`](src/marshmallow/schema.py#L534-L546) |
| `ErrorStore.store_error`（index 包装/合并） | [`src/marshmallow/error_store.py:17-60`](src/marshmallow/error_store.py#L17-L60) |
| `ValidationError.normalized_messages` | [`src/marshmallow/exceptions.py:15-48`](src/marshmallow/exceptions.py#L15-L48) |
| `is_collection`（排除 str/Mapping） | [`src/marshmallow/utils.py:62-64`](src/marshmallow/utils.py#L62-L64) |
| 官方流水线顺序文档 | [`docs/extending/pre_and_post_processing_methods.rst:153-177`](docs/extending/pre_and_post_processing_methods.rst#L153-L177) |
| `pass_original` 批量逐项语义（3.x 变更） | [`docs/upgrading.rst:525-559`](docs/upgrading.rst#L525-L559) |
| 关键测试：PassOriginal / 形状矩阵 / 错误处理 / skip | [`tests/test_decorators.py:130-209`](tests/test_decorators.py#L130-L209)、[`453-482`](tests/test_decorators.py#L453-L482)、[`652-690`](tests/test_decorators.py#L652-L690)、[`721-832`](tests/test_decorators.py#L721-L832) |
