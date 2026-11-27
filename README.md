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

## 核销服务（`redeem/`，Python 3.11 标准库）

按题述分工落地的本地服务，四个角色各有独立入口，互不共享身份字段：

| 角色 | 持有的标识 | 能看到什么 | 看不到什么 |
| --- | --- | --- | --- |
| 登记机构 | owner、原始资格 id、凭据代次 | 资格/凭据签发与停用（`entitlements`、`credential_changes`） | 网点交易明细 |
| 领用网点 | 本站 local_ref、operator 身份 | 本站持有证明、本站预留与实际结算结果 | owner、settlement_ref、credential、邻站记录 |
| 份额清算方 | 资格 id（settlement_ref） | 共同限额账、按业务编号的争议轨迹、事件审计 | owner、任何 local_ref |
| 持证人 | 经核验的本人入口 | 本人分品类余额与凭据代次状态 | 网点编号、柜台事件、他人份额 |

### 处理顺序与判定口径

* 柜台事件按 `received`、凭据变更按 `seen` 进入清算；同一时刻先应用登记机构变更。业务合规性用事件自身的 `occurred` / `effect_at` 判断，到达顺序只代表清算方当时掌握的信息——晚到的交货或撤销不会改写其他网点已经拿到的预留判定。
* 每个资格 id 一条独立份额账，品类、季节互不混算。`available = ceiling - 净结算 - 在途预留`，撤项后恒为 0。
* 预留（reserve）依次校验：本站有效协议（merchant_terms）→ 凭据在业务时刻未停用/资格未撤项 → 共同限额下可用份额足够。被拒预留不占份额，但保留拒绝原因给柜台视图。
* 交货（deliver）只按实际数量结算，预留余量当场恢复；交货数超过预留数直接拒绝。停用前合规受理的预留，其交货仍可结算。
* 撤销申请（close）只登记不释放份额；只有 not_delivered 或实际交货才结清原预留。
* 补发（lost_and_replaced）停用旧凭据代次，新凭据继续挂在同一资格的同一余额上；在途正当预留不释放。
* 退货（return）只回调同一资格确已结算的部分，累计退货不得超过实际交货；撤项品类的退货不会重新放开购买额度。

### 模块

```
redeem/
  models.py     领域模型：资格份额账、凭据代次、交易状态、拒绝原因、快照
  ingestion.py  只读加载 feeds 并校验来源间引用
  engine.py     清算引擎：按到达顺序处理变更与柜台事件，输出份额账/交易/审计快照
  views.py      分角色视图与访问控制（柜台/持证人/清算/本地演练报告）
  cli.py        命令行入口
  server.py     仅绑定 127.0.0.1 的 HTTP 服务
```

### 命令行

```sh
# 本机全量演练报告（含登记侧 owner，仅用于本地核对）
python3 -m redeem.cli --feeds feeds report

# 柜台视图（operator 必须是该站点协议内的已核实身份）
python3 -m redeem.cli --feeds feeds store --operator p21 --site store-a
python3 -m redeem.cli --feeds feeds store --operator p27 --site store-b

# 持证人本人入口：分品类余额
python3 -m redeem.cli --feeds feeds holder --owner p65

# 清算人员：按业务编号处理争议、核对总量、查看审计轨迹
python3 -m redeem.cli --feeds feeds dispute --staff c1 --txn t-1
python3 -m redeem.cli --feeds feeds totals --staff c1
python3 -m redeem.cli --feeds feeds audit --staff c1
```

### 本地 HTTP 服务

```sh
python3 -m redeem.server --feeds feeds --port 8770
```

* `GET /healthz`
* `GET /store/<site>?operator=<身份引用>` —— 越站操作返回 403，缺身份返回 401
* `GET /holder/<owner>` —— 仅本人入口
* `GET /clearing/totals?staff=<工号>`、`GET /clearing/audit?staff=<工号>`
* `GET /clearing/dispute/<业务编号>?staff=<工号>` —— 未知编号返回 404

### 自带 feeds 的演练结论

| 资格 | 关键过程 | 最终份额 |
| --- | --- | --- |
| e-1（p65, urea, 100） | t-1 预留 75 后，邻站 t-2 申请 60、补发后 t-3 申请 40 均因在途占用被共同限额拒绝；close 与 deliver 交错到达，撤销申请未释放份额，最终交货 55、退货 10 | 净结算 45，可用 55 |
| e-2（p65, dap, 40） | 撤项生效前预留 30、交货 20 仍合规结算；撤项后退货 8 只回调已结算部分，额度不重新放开 | 净结算 12，撤项，可用 0 |
| e-3（p71, urea, 70） | 仅有持证证明、无柜台事件，新项目领用者可被本站识别 | 可用 70 |
| e-4（p65, dry-28, urea, 90） | 不同季节独立份额，无事件 | 可用 90 |

## 本地运行

使用 Python 3.11 标准库。启动只读资料服务后可查看各来源当前准备好的输入文件：

```sh
python3 -m http.server 8765 --bind 127.0.0.1 --directory feeds
```

资料目录为 `http://127.0.0.1:8765/index.json`。

```sh
python3 -m unittest discover -s tests -v
# 隔离模式（忽略环境变量与当前目录注入）同样通过：
python3 -I -m unittest discover -s tests -v
```

`tests/test_feeds.py` 核对演练资料的字段、索引及来源间的引用；`test_engine.py`
固定共同限额、预留/交货/撤销/补发/撤项/退货规则；`test_views.py` 固定三个
入口的身份隔离；`test_server.py` 覆盖 HTTP 路由与 401/403/404。
