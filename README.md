# 农资凭据的分品类匿名核销

用于推广站、柜台和份额清算方的合成对接资料。公开柜台引用和登记处的内部人员标识各自保存。

## 数据接口

各来源用 UTF-8 的 JSON 数组交付，各文件保留来源自己的标识。索引给出各路资料的归属。逗号连接的字段表示同一记录中的多项取值，`null` 表示来源没有提供相应信息。时间字段采用索引所列起点后的分钟数；事件先后按相关来源给出的时刻理解，数组位置仅用于陈列。所有人员、机构和业务编号仅供本地演练。
字段名用原系统的英文约定。请求状态以各端交付的原始记录为准，包含证据引用的字段并非可用凭据。

| 文件 | 来源 | 约定 |
| --- | --- | --- |
| `entitlements.json` | 推广登记 | ceiling 的单位为演练数量单位。同一份额可有新旧两个凭据代次，id 是清算专用编号。 |
| `presentations.json` | 持证证明方 | local_ref 只可在本站识别；settlement_ref 是份额清算方可解读的合成引用。 |
| `counter_events.json` | 各领用网点 | reserve 为备货请求，close 为撤销申请，not_delivered 为柜台确定未交货。deliver 和 return 为柜台已经确认的实际交付和部分退货。 |
| `credential_changes.json` | 登记机构 | lost_and_replaced 停用旧凭据，withdraw_entitlement 终止指定份额的后续使用。 |
| `merchant_terms.json` | 网点协议 | operator 是获准在本站办理的已核实身份引用。 |

## 本地运行

使用 Python 3.11 标准库。启动只读资料服务后可查看各来源当前准备好的输入文件：

```sh
python3 -m http.server 8765 --bind 127.0.0.1 --directory feeds
```

资料目录为 `http://127.0.0.1:8765/index.json`。

```sh
python3 -m unittest discover -s tests -v
```

测试核对演练资料的字段、索引及来源间的引用。
