# SUMOU TUWAIQ AUTO TRADE — Render Deployment Guide

## 1. Deploy to Render (Web Service)
1. Upload this folder to a GitHub repository.
2. On [Render](https://render.com), click **New + -> Web Service** and connect your repository.
3. Render settings:
   - **Runtime**: Python 3
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `uvicorn main:app --host 0.0.0.0 --port $PORT`
   - *(Optional)* Add environment variable `WEBHOOK_SECRET` for TradingView alert security.

## 2. TradingView `|SMU|BOOM|` Webhook Setup
Set your TradingView Alert **Webhook URL** to:
`https://<your-render-app>.onrender.com/webhook/smuboom`

### Buy Signal JSON Payload:
```json
{
  "action": "BUY",
  "ticker": "{{ticker}}",
  "company": "{{ticker}}",
  "price": {{close}},
  "tp1": 140.00,
  "tp2": 145.00,
  "tp3": 150.00,
  "sl": 132.00
}
```

### Close / Trailing Stop / Target Hit JSON Payload:
```json
{
  "action": "TRAILING_STOP",
  "ticker": "{{ticker}}",
  "price": {{close}}
}
```
