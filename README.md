# Binance 多空比排行看板

本目录是一个独立的小看板，不改动策略文件。

## 功能

- 选取 Binance USDT 永续合约里 24h 成交额前 100 的币种。
- 每个币抓三项 30m 多空比数据：
  - 多空账户数比：`globalLongShortAccountRatio`
  - 大户账户数多空比：`topLongShortAccountRatio`
  - 大户持仓量多空比：`topLongShortPositionRatio`
- 页面可按任意一个指标从高到低或从低到高排序。
- 启动后马上抓一次最新数据，后台每 30 分钟刷新一次。

## 启动

```powershell
cd E:\future2\Plan\binance_sentiment_dashboard
python server.py
```

然后打开：

```text
http://127.0.0.1:8765
```

只想测试能不能抓到数据，可以运行：

```powershell
python server.py --once
```
