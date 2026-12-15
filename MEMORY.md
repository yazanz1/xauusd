# Memory — xaubot

עודכן לאחרונה: 2026-12-16 (m5_bars)

זה קובץ הזיכרון החי של האסטרטגיה. בכל שיפור — לעדכן כאן **ואת** `STRATEGY.md`.

## מצב נוכחי

- העתקת איתותים מ-`wick_strategy` ל-MT5 (VPS/מקומי); `MAGIC=260860`
- `active_filters()` תמיד `[]` (`STRATEGY` ב־`.env` לא משפיע). פילטרים חיים: **MINTP** `block` (≤`MINTP_USD=5`), **FAR** `shadow` (`FAR_MAX_USD=5`, `london,ny`), **ATR15** `shadow` (mid `13–18.7` Wilder M15 מהמטמון). ברירת MODE בקוד = `off`. אין I/O נוסף לפני `order_send`.
- **RANGEV** `shadow` (ברירת קוד `shadow`): `would_block` כאשר `0.75 ≤ range_sofar / V < 1.25` בסגירת נר האיתות (`entry_time`+5 דק׳); אחרי ATR15, לפני preopen; מהמטמון של `range_live.py` בלבד, ואם המטמון לא מעודכן — חישוב אחרי fill. `V = min(ATR14, ADR14)` על D1 סגורים; יום = יום שרת
- `range_live` (`RANGE_LIVE=1`, ברירת מחדל): housekeep כותב שורה לדקה לטבלת `range_live` (high/low/טווח/V/ON/IB/atr15). חזרה מלאה: `RANGE_LIVE=0` + `RANGEV_MODE=off`
- `m5_bars` (`M5_BARS_LOG=1`, ברירת מחדל): housekeep אחרי `range_live` כותב נרות M5 סגורים לטבלת `m5_bars` (רישום בלבד ל־G1/G2). חזרה: `M5_BARS_LOG=0`
- סריקת כניסות כל `POLL_SEC` (ברירת מחדל **1** שנ׳); ניהול נעילה/sync כל `MANAGE_SEC` (ברירת מחדל 1); housekeeping (atr15 + range_live + m5_bars + gann/statics/orphans) כל `HOUSEKEEP_SEC` (ברירת מחדל 60). לוג עלייה: `wick table=…` + `Bot start` (כולל mintp/far/atr15/range_live/rangev) + `Resume open trades: N`
- איתות חדש: `open` + אין `mt5_ticket` + אין `copied_at`
- כניסה בשוק: long=BUY, short=SELL עם SL/TP מהשורה
- נפח: `LOT_SIZE × lot_mult` (חסר / לא תקין / 0 → 1; תקרה 1, רצפה 0.05). `LOT_SIZE` ב־`.env` לא משתנה
- `preopen_check` (`PREOPEN_CHECK=1`; VPS: `PREOPEN_MODE=block`): דילוג סופי אם Pine כבר סגר / נגע SL/TP / עבר נעילה; `OPEN_LOCKED` עם SL=30% או סטופ מקורי אם lock צפוף ל־stops. `copied_at` רק בסופי/הצלחה — slip/`max_open` משאירים null ל־retry
- ברירת מחדל `DRY_RUN=0` — מסחר חי (לבדיקה: `DRY_RUN=1` ולוודא `mt5_error` עם "DRY_RUN would …")
- הגנות: `MAX_AGE_SEC=180` (תקרה), סליפג׳ `min(MAX_SLIP_USD=1.5, MAX_SLIP_STOP_FRAC=0.20 × |entry−stop|)`, `MAX_OPEN=6`, claim על `copied_at`
- אחרי מילוי: `mt5_ticket` + `mt5_fill_price` + `bot_lock_state=none` + `orig_stop` + `tp_dist`/`far_dist`/`shadow_far`/`atr15`/`shadow_atr15` + תיוג טווח `range_*`/`shadow_rangev` (לא דורסים `entry`). ShadowFilter → לוג + `bot_events` רק על שורות שנפתחו
- נעילה **40/30** על `bot_lock_*`: זיהוי M1 מ־`entry_time+5m` ראשון; אם לא נגע ו־`PINE_LOCK_SYNC=1` (ברירת מחדל) ו־webhook `lock_state=locked` → גיבוי `set_sl` ל־30% של הבוט (`bot_lock_source=pine`). אם מחיר כבר עבר 30% → סגירה בשוק כ־lock
- לא קוראים את `stop` אחרי פתיחה לנעילה/סיווג (הוובהוק עלול לדרוס ל־lock_sl) — רק `orig_stop` / `bot_lock_sl`
- מעקב: `mt5_ticket` + `mt5_closed_at` ריק + `date_idt` ב־7 ימים. לא לפי `status`
- `PINE_EXIT_SYNC`: אם `status=closed` והפוזיציה עדיין פתוחה >`PINE_EXIT_SYNC_SEC` (ברירת מחדל 3) מ־`updated_at` → סגירה בשוק; `safe_close`: 10036=`already_closed`, 10029=`frozen_retry` (בלי `mt5_error`, ניסיון בסבב הבא)
- סגירת MT5 כותבת רק `mt5_close_price` / `mt5_closed_at` (UTC) / `mt5_profit` / `mt5_exit_reason`
- יתומים: פוזיציית MAGIC 260860 בלי שורה במעקב → לוג ORPHAN (לא סוגר)
- סטטיסטיקה יומית מ־`wick_strategy` → `gold_statics`
- לוג: `logs/bot.log` (סיבוב חצות, 14 יום); `httpx` שקט; אירועים חשובים → `bot_events` (תור ברקע, ניקוי >30 יום)
- מדידת זמנים (`TIMING_LOG=1`): `bot_events` `timing` + עמודות `bot_seen_at` / `bot_order_sent_at` / `bot_filled_at`; `mt5_disconnect`/`mt5_reconnect`; 10018 בלי retry
- Timeouts: Supabase/HTTP 10s אמיתי; MT5 בלי threads — רק WARNING אם איטי (`MT5_SLOW_WARN_SEC`); `bot_events` ברקע (5s insert, drop אם התור מלא); `Slow cycle` אם סבב >15s; watchdog כותב `age=`+`StaleSec` ו־`restart` ל־`bot_events`

## נקודת חיתוך — 2026-09-21

לפני התאריך, בשורות עם `mt5_ticket`, `exit`/`exit_reason` משקפים MT5 (נדרסו). אי אפשר לשחזר את ה-Pine המקורי.  
מהתאריך: `exit`/`exit_reason` של ה-Pine; הביצוע ב־`mt5_*`. שורות בלי `mt5_ticket` תמיד Pine.

## יומן VPS

כל העלאה ל־VPS מתועדת ב־[VPS_UPDATES.md](VPS_UPDATES.md).  
⭐ חשוב להשוואה: cutover wick 40/30 + `bot_lock_*` (2026-11-22); וגם 50/30→40/35 (2026-09-12).

## החלטות שחייבות להישאר

- service role וסיסמת MT5 ב-`.env` בלבד
- חיבור MT5 מדליק אוטומטית Algo Trading אם כבוי (Ctrl+E)
- ברירת מחדל `DRY_RUN=0` (מסחר חי); אפשר `DRY_RUN=1` רק לבדיקה בלי פקודות
- לא לפתוח אותו `id` פעמיים (`mt5_ticket` / claim)
- לא להשאיר שני טרמינלי MT5 פתוחים במקביל
- MAGIC נפרד מפריצה (260860 מול 260831); חזרה לפריצה רק דרך git history
- נוסחת 40/30 מ־`entry`+`tp` של הוובהוק; רצפת הקלאמפ היא `mt5_fill_price`

## כשמשפרים אסטרטגיה

1. לעדכן את הבלוק "מצב נוכחי" כאן
2. לעדכן את `STRATEGY.md` (כללים + שורת changelog עם התאריך)
3. לעדכן את `.cursor/rules/xaubot-strategy.mdc` אם כלל הביצוע השתנה
4. בהעלאה ל־VPS — ערך חדש בראש `VPS_UPDATES.md` (hook מזכיר ב־`git push`)
