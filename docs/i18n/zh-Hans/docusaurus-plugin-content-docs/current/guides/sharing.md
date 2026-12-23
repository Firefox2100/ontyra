---
title: 共享记忆
---

在多用户模式下，一个账户可以让另一个账户读取某一条记忆。共享按记忆和修订版本进行：接收方只能得到
这段文字，看不到它的历史、证据或相邻记忆。修订该记忆后，原共享失效，需要重新共享。

只有真人（human 凭据）可以共享、接受或拒绝。代理可以读取，并在共享被接受后检索到它。

## 共享与撤回

```bash
curl -X PUT  -H "Authorization: Bearer $ALICE" -H 'content-type: application/json' \
  -d '{"recipient": "bob"}' http://127.0.0.1:8787/v1/memories/<id>/share
curl -X DELETE -H "Authorization: Bearer $ALICE" http://127.0.0.1:8787/v1/memories/<id>/share/bob
```

`GET /v1/shares/outgoing` 列出谁可以读取你的哪些记忆。全局空间中的记忆、会话片段以及由其他记忆
派生的记忆不能共享。

## 接受或拒绝

新的共享不会进入接收方的回忆或搜索。接收方可用 `GET /v1/shares/incoming` 查看收到的共享（不含正文），
用 `GET /v1/memories/<id>/shared`（或 `get_shared` 工具）阅读某一条，然后接受自己看到的那个修订版本：

```bash
curl -X POST -H "Authorization: Bearer $BOB" -H 'content-type: application/json' \
  -d '{"revision": "<revision>"}' http://127.0.0.1:8787/v1/shares/<id>/accept
curl -X DELETE -H "Authorization: Bearer $BOB" http://127.0.0.1:8787/v1/shares/<id>
```

第二个调用用于拒绝或移除。已接受的共享只在回忆或搜索明确要求时出现（`include_shared` 或
`shared_only`），标记为共享证据，绝不会作为必须遵守的规则。

## 限制与账户

`ONTYRA_LIMITS__MAX_GRANTS` 限制一个账户最多共享出多少条记忆（公开部署默认 1000，本地不限）。
停用（retire）账户会撤回它发出的共享；账户被禁用期间，其共享无法读取。账户导出包含双向的共享记录。
