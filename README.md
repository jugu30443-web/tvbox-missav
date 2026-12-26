# tvbox-missav

TVBox / 影视仓 py 版用的 MissAV 直连爬虫源（单文件，不走桥接）。

## 用法

配置地址（TVBox 里填）：

```
https://cdn.jsdelivr.net/gh/jugu30443-web/tvbox-missav@main/missav_direct.json
```

或手动加源：

```json
{"key":"missav_direct","name":"💥MissAV直连💥","type":3,
 "api":"https://cdn.jsdelivr.net/gh/jugu30443-web/tvbox-missav@main/missav_direct.py",
 "searchable":1,"quickSearch":1}
```

## 前提

1. 客户端内置 Python 要有 **curl_cffi**（missav.ai 有 Cloudflare 盾，普通 requests 会 403）。
2. 设备要能访问 missav.ai（国内需要梯子）。
3. 播放走 `c.surrit.com` 的 m3u8，必须带 `Referer: https://missav.ai/`（playerContent 已带）。

## 文件

- `missav_direct.py` — 爬虫源（homeContent / categoryContent / detailContent / searchContent / playerContent）
- `missav_direct.json` — TVBox 配置
