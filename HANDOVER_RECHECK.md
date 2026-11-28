# 排练中的复听交班

场务给一场已开场的排练发起一次交班。甲乙两台继续监听，也可以派对方复听指定通道。复听实办按本站冻结接线路径和提示线记录整数 dB。使用 README 的开场剧本和样例即可办理。

## 请求和原件

沿用原有 JSON POST 调用。命令、派单、实办和标记回执均以完整原件转交。原件沿用 `{kind,data,mac}` 外层，按原件取得编号的规则见 README。把控台返回的本站命令交给相应台位。同一台的派单和实办共用从 1 起的复听原序。首次记点的 `last_sequence` 是此前最后一笔复听原序，尚无复听事实时为 0。

| 服务 | 入口和请求 | 返回 |
| --- | --- | --- |
| 控台 | `/handover/start` 接 `session, handover` | `commands` 按台位给出本次命令。 |
| 台端 | `/recheck/send` 接 `session, operation, target, channel` | 完整派单原件。`operation` 是本站在本场的派单操作号。`data` 可查本站 `desk`、`sequence`、`operation`、对台 `target` 和其通道 `channel`。 |
| 台端 | `/recheck/perform` 接 `session, order, db`，可带本站 `command` | 完整实办原件。`data` 可查本站 `desk`、`sequence`、派单原件号 `order_id`、实听 `channel, db, path, over_limit` 及此读数使用的冻结开场出处。 |
| 台端 | `/handover/mark` 接 `command` | 完整交班点原件，`data` 可查 `session, desk, handover, last_sequence`。 |
| 控台 | `/handover/seal` 接 `session, handover`，可带 `marks, orders, performed` 原件数组 | 齐备时给 `status: sealed`、`volume_id`、`prefixes` 和 `pending_rechecks`。待补时给 `status: pending`、欠交班点台位 `missing_marks`、已知欠序 `missing_sequences`（按台位，省略无缺口的台位）和卷内实办对应的欠派单原件号 `missing_orders`。 |
| 控台 | `/handover/volume` 接 `volume_id` | 固定原卷，含 `volume_id, session, handover, marks, orders, performed, prefixes, pending_rechecks`。 |

两台凭本站开场信息离线派单或实办。指定台才可办该单。同号同参复领已提交原件，错场、错台或同号异参返回 409。实办以原单和实际读数为办理依据。本场已受理的交班命令复领原点，换一个交班号返回 409。已取得的命令能在控台断开后交本站。随单同到且本站尚未记点时，本次实办可以在切点之前或之后，交班按本站实际受理先后判定。若命令已单独受理，随后到的复听单照办，原点仍可复领。

## 收件和查卷

三种原件可分批、倒序递交。控台核对本场及冻结开场、原件来源、台内原序和实办引用的确切派单。重复递交同一原件可续办，发生串场、错台或身份冲突时整批退回。缺件时留存本批已经确认的原件，等待真正交齐。实办携带的派单编号能指出欠哪张原件。即使手头已经知道派单内容，也须等派单原件实收。

`prefixes` 按台位给出卷内最后复听序号。交班点前的派单和实办逐笔入卷。有卷内实办必须带进更后的原派单时，该台前缀只延至所需派单，沿途所需原件逐笔实收。更晚的无关复听事实即使已经送来，也不进入本卷。卷内已派且实办未入卷的原单，其原件号进入 `pending_rechecks`。`marks` 按开场声明的台位顺序，`orders`、`performed` 和待复听号分别按台位声明顺序再按原序给出。签成后再次查询或签领可取回同一卷。新到的实办继续办理，原卷仍记录交班时的责任。

## 演练

先发乙的 Y，保留原件待甲签后才实办。甲记点后顺次派 W 和 X，乙收到 X 时同交乙的命令，随后再单独请求乙的交班点。若乙的切点先成立，卷只收 Y。若乙先实办 X，卷须收两侧 X，且少交甲在 X 前的 W 时仍待补。W 随扩入前缀入卷时和 Y 一起列为待复听。签卷后让甲继续听查并办成 Y，按原件号查看此前的交班判定，再办理普通散场。

另在两台记点前，甲派 W 和 Z，乙办 Z 后丢失回包。重开乙台复领 Z。先交实办、后交两个交班点，仍欠派单 Z。交 Z 后仍欠 W，补齐再签。卷内 Z 有完整的派单和实办，W 待复听。

实现功能后，`python3 -B handover_cases.py` 走正常开场和上述请求并展示实际卷面结果。由 `.pointwise-runtime.json` 的业务核验与演示运行交班场景，原 `python3 -B check_project.py` 继续执行。清单沿用现有运行方式和参数数组，核验断言失败时以非零退出码结束。
