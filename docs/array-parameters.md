# 数值参数数组

参数字面量和变量沿用现有 `value_type`／`value`，新增三种一维数组：

| value_type | value 示例 | 对应 GRC 参数 |
|---|---|---|
| `integer_array` | `[1, 0, -1]` | `int_vector` |
| `number_array` | `[0.25, 0.5, 0.25]` | `real_vector`、`float_vector` |
| `complex_array` | `[{"real": 0.5, "imag": -0.25}, 1]` | `complex_vector` |

整数数组也可用于实数／复数参数，实数数组也可用于复数参数。反向转换拒绝。复数数组中的普通数字表示虚部为零。数组必须为一维，元素不能是字符串、布尔或非有限数值。空数组能否用于某个块，由 GRC 的具体约束决定。

FIR 系数可直接声明：

```json
{
  "taps": {
    "kind": "literal",
    "value_type": "number_array",
    "value": [0.25, 0.5, 0.25]
  }
}
```

也可在 `variables` 中声明 `{"id":"taps","value_type":"number_array","value":[0.25,0.5,0.25]}`，参数使用 `{"kind":"variable_ref","variable_id":"taps"}`。Web API 的 `set_variable` 同样接受这三种类型，仍经过完整 IR 校验；本次没有新增前端数组编辑器。

Schema 复用同一份 typed value 约束；引用校验器根据目录参数类型检查，包括 FIR 的 `${type.taps}`；生成器将数组转换为 Python 列表和复数字面量。没有新增参数绑定种类、表达式求值器或按具体滤波器编写分支。`raw` 参数继续允许数据数组，其他未知或未解析的参数类型不会自行放行数组。

现有标量 IR 保持兼容。此扩展只处理参数数据，没有扩展流端口 vlen、动态端口或函数调用。

验证覆盖 Schema 的元素／形状错误、字面量与变量、类型提升与不匹配、非有限元素，以及真实 GRC 生成／回读、grcc 编译和有限文件流图执行。实数及复数 FIR 系数均以字面量、变量两种方式运行，并核对实际 taps。
