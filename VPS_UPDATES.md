# VPS Updates — xaubot

יומן העלאות ל־Windows VPS. בכל `git push` / `git pull` על ה־VPS — להוסיף ערך **בראש** הקובץ (מתחת לכותרת זו).

תזכורת אוטומטית: `.cursor/hooks.json` + `.cursor/hooks/vps_update_reminder.py` — לפני/אחרי `git push` ב־Cursor מזכירים לעדכן את הקובץ.

פורמט ערך חדש:

```text
## YYYY-MM-DD — כותרת קצרה
- Commit: `<hash>` (אם יש)
- מה עלה / מה השתנה (מפורט)
- הערות הפעלה ב־VPS (pull, restart watchdog, וכו')
```

סימון: `⭐ חשוב להשוואה` = שינוי שישמש להשוואת ביצועים / נעילות / יומן מול תקופות קודמות.
`⭐ גרסת ברירת מחדל (תאריך)` = הגרסה שנשמרה כנקודת חזרה בתאריך הזה (תג git + גיבוי .env).

---

## pending — 2026-12-19 — range_live לא כותב כשהשוק סגור

- Commit: `f5d8526` (מקומי; טרם נדחף)
- `range_live._snapshot`: לא כותבים שורה אם הנר הסגור האחרון ישן מ־`RANGE_STALE_MIN` דקות (ברירת קוד 10). לוג INFO פעם אחת בכניסה וביציאה ממצב stale.
- הגנה ישירה מול שורות שבת מזויפות; לא משנה refresh / תיוג עסקאות / היסט שרת.
- **VPS:** `git pull` + restart כשאין פוזיציה. אין SQL ואין חובה ב־`.env` (`RANGE_STALE_MIN` אופציונלי).

## 2026-12-16 — m5_bars (רישום נרות M5 של הברוקר)

- Commit: `ba051a3` (מקומי; טרם נדחף)
- מודול `m5_bars.py`: שלב housekeep אחרי `range_live` כותב נרות M5 **סגורים** לטבלת `m5_bars` (upsert לפי `bar_utc`). רישום בלבד — אין שינוי בפתיחה / נעילה / יציאה.
- חלון ראשון 48 שעות; אחר כך מהנר האחרון בזיכרון −10 דק׳. המרת זמן כמו `m1_bars_since` (`server_utc_offset`).
- **`.env`:** `M5_BARS_LOG=1` (ברירת מחדל בקוד). SQL: `sql/m5_bars_16-12.sql` (Claude מריץ לפני restart).
- **VPS:** `git pull` → הרצת SQL → `M5_BARS_LOG=1` ב־`.env` → restart כשאין פוזיציה.
- **חזרה:** `M5_BARS_LOG=0` + restart. הטבלה נשארת.

## ⭐ חשוב להשוואה — 2026-12-16 — PINE_LOCK_SYNC (גיבוי נעילה לפי webhook)

- Commit: `3ef911b` (מקומי; טרם נדחף)
- כש־M1 של הברוקר לא נגע ב־40% אבל Pine כתב `lock_state=locked`, הבוט נועל בכל זאת ל־30% (`lock_sl_price` של הבוט) אם `PINE_LOCK_SYNC=1` (ברירת מחדל).
- `bot_lock_source` = `m1` | `pine` (SQL `sql/wick_bot_lock_source.sql`); ב־`bot_events` kind=`lock` → `data.source` (+ `pine_lock_sl` כשמקור pine).
- FeedGap (3.4) נשאר לפני הגיבוי; הזיהוי M1 / נוסחת 40/30 / `_try_set_lock_sl` ללא שינוי לוגיקה.
- **VPS:** `git pull` + להוסיף `PINE_LOCK_SYNC=1` ל־`.env` + להריץ את ה־SQL + restart כשאין פוזיציה פתוחה. חזרה: `PINE_LOCK_SYNC=0`.

## ⭐ חשוב להשוואה — 2026-12-10 — range_live + RANGEV shadow (עדיין לא הועלה ל-VPS)

- Commit: `5181851` (נדחף ל־origin/main).
- מודול חדש `range_live.py`: טווח יומי חי מנתוני MT5 של הברוקר. יום = יום שרת (00:00 שרת = 17:00 ניו יורק).
  - יומי: `V = min(atr_d, adr_d)` — Wilder ATR(14) ו־ADR(14) על נרות D1 סגורים שלפני היום (נר עם high−low ≤ 1.0 לא נספר). נטענים 70 ימים אחורה (~50 נרות).
  - תוך־יומי: מטמון M1 מצטבר ליום השרת — `day_open` / `day_high` / `day_low`, טווח לילה ON (עד 16:30 שרת), טווח IB (16:30–17:30 שרת). רק נרות סגורים. איפוס במעבר יום שרת.
- טבלת `range_live`: שורה אחת לדקה מתוך housekeep (upsert לפי `ts`). אין שורה כשאין ליום השרת נר M1 סגור (סוף שבוע / הפסקה יומית).
- תיוג כל עסקה שנפתחה (באותו UPDATE של ה־fill), לפי סגירת נר האיתות (`entry_time` + 5 דק׳):
  `range_server_day`, `range_calc_at`, `range_day_high`, `range_day_low`, `range_sofar`, `range_v`, `range_atr_d`, `range_adr_d`, `range_ratio`, `range_on`, `range_ib`, `shadow_rangev`.
- RANGEV **shadow**: `would_block=1` כאשר `0.75 ≤ range_sofar / V < 1.25`. רק רישום: שורת לוג `ShadowFilter rangev …` + `bot_events` (`shadow_filter`, `data.filter=rangev`). שום דבר לא נחסם.
- מיקום ב־`open_signal`: אחרי ATR15, לפני preopen. לפני `order_send` קוראים רק מהמטמון (בלי MT5 / Supabase). אם המטמון עוד לא מגיע לסגירת נר האיתות — החישוב נעשה אחרי ה־fill.
- שורת העלייה `Bot started.` ואירוע `start` כוללים `range_live` / `rangev_mode` / `rangev_lo` / `rangev_hi`.

**מה לא השתנה:** slip gate, LOT_SIZE, lot_mult, `lock.py`, MINTP / FAR / ATR15, לוגיקת יציאה, PINE_EXIT_SYNC, סדר הבדיקות הקיימות ב־`open_signal`, תזמון `order_send`. אין `order_send` חדש.

**.env ב-VPS (להוסיף):**
RANGE_LIVE=1, RANGEV_MODE=shadow, RANGEV_LO=0.75, RANGEV_HI=1.25
(ברירות הקוד זהות: בלי השורות האלה הבוט עדיין יכתוב ל־`range_live` וירוץ ב־shadow.)

**SQL:** `sql/range_live_10-12.sql` — הוחל על Supabase ב־10.12 (migration `range_live_10_12`). לא להריץ שוב.

**הערות הפעלה:**
- `git pull` → להוסיף את 4 השורות ל־`.env` → restart watchdog. בלוג העלייה לחפש `range_live.refresh_daily day=… v=…`.
- ב־70 העסקאות האחרונות עם `bot_seen_at` הבוט ראה את האיתות חציון 7.9 שנ׳ אחרי סגירת נר ה־5 דק׳ (טווח 4–10 שנ׳), וה־housekeep רץ פעם בדקה בפאזה אקראית. לכן רק בערך באחת מכל 8 עסקאות המטמון כבר יכיל את נר ה־M1 האחרון לפני ה־order; בשאר התיוג יחושב אחרי ה־fill. ב־shadow זה לא משנה. **לפני מעבר ל־`RANGEV_MODE=block` צריך לשנות את תזמון הרענון** — אחרת החסימה תפעל רק בערך באחד מכל 8 איתותים.
- מחזור housekeep הוא 60 שנ׳ ועוד זמן הריצה שלו, ולכן בערך 10–20 דקות ביום יישארו בלי שורה ב־`range_live`. `HOUSEKEEP_SEC=55` סוגר את הפער (עדיין לכל היותר שורה אחת לדקה).

**חזרה:** `RANGE_LIVE=0` + `RANGEV_MODE=off` ב־`.env` → restart. כששניהם כבויים אין שום קריאה ל־`range_live` ואין כתיבת עמודות `range_*`.

**בדיקות:** 50 עברו (`test_filters_live.py`, `test_range_live.py`, `test_section_9.py`), כולל `covered_until` רק עד הנתונים שהתקבלו (חסד 20 שנ׳, `_LATE_BAR_GRACE`). לא נבדק מול טרמינל MT5 חי.

## ⭐ חשוב להשוואה — 2026-12-08 19:19 (שעון ישראל) — העלאה ל-VPS: timing + POLL_SEC=1 + MINTP/FAR/ATR15

- הקוד ב-VPS עבר מ-`571fe39` ישירות ל-`a6ffacc` (git pull פעמיים: 571fe39→bb5ce6f→a6ffacc).
  נכנסו יחד שני ערכים: 2026-12-07 (f355e79 + bb5ce6f) ו-2026-12-08 (3830579 + a6ffacc).
- הפעלה: restart ל-watchdog ב-19:19 (17:19:40 UTC), בלי פוזיציות פתוחות.
  לפני כן: פוזיציית NY שורט (ticket 2518445191) נסגרה ידנית מהנייד ב-19:17, ‏−84$.
- אירוע start ב-bot_events: commit=a6ffacc, poll_sec=1, manage_sec=1, housekeep_sec=60,
  mintp_mode=block (5), far_mode=shadow (5, london,ny), atr15_mode=shadow (13–18.7), resume_open=0.
- לוג: `atr15.refresh bars=165 cache=152 last_closed=2026-12-08T17:00:00+00:00`.

**מה נוסף / השתנה:**
- מדידת זמנים: bot_events kind=timing; עמודות bot_seen_at / bot_order_sent_at / bot_filled_at (נכתבות אחרי fill או עם skip, בלי כתיבה לפני order_send).
- בדיקת כניסות כל 1 שנ' (היה 5). ניהול נעילה/sync כל 1 שנ' בנפרד. gann/statics/orphans כל 60 שנ' (housekeep), גם בלי פוזיציה.
- mt5_disconnect / mt5_reconnect ב-bot_events. retcode 10018 (Market closed): mt5_error בלי retry.
- MINTP **block**: לא נכנסים אם |tp−entry| ≤ 5$ (כל הצבעים). נבדק לפני slip. דחייה עם mt5_error `min_tp dist=..`.
- FAR **shadow**: לונדון/NY, d×(entry−broken_level) > 5$ → would_block=1. רק רישום.
- ATR15 **shadow**: Wilder ATR(14) על M15 של MT5, 13 < atr ≤ 18.7 → would_block=1. רק רישום.
- עמודות חדשות ב-wick_strategy: tp_dist, far_dist, shadow_far, atr15, shadow_atr15. אירועי shadow_filter ב-bot_events.

**מה לא השתנה:** slip gate (MAX_SLIP_USD / MAX_SLIP_STOP_FRAC), LOT_SIZE, lot_mult, נעילה 40/30, לוגיקת יציאה, PINE_EXIT_SYNC_SEC, PREOPEN. Pine בחי נשאר v3.2 (התראה 6133476228). אין block על FAR או ATR15.

**.env ב-VPS (שונה/נוסף):**
POLL_SEC=1 (היה 5), MANAGE_SEC=1, HOUSEKEEP_SEC=60, TIMING_LOG=1,
MINTP_MODE=block, MINTP_USD=5.0, FAR_MODE=shadow, FAR_MAX_USD=5.0, FAR_COLORS=london,ny,
ATR15_MODE=shadow, ATR15_LO=13.0, ATR15_HI=18.7

**SQL:** sql/wick_bot_timing_columns.sql + sql/wick_filters_08-12.sql — הוחלו על Supabase לפני ההעלאה.

**גיבוי וחזרה:**
- תג git `live-2026-12-08` → `571fe39` (נשמר ב-VPS וב-GitHub).
- גיבוי `.env`: `C:\bots\xauusd\.env.backup-2026-12-08` (ה-.env מלפני ההעלאה).
- חזרה מלאה: `git checkout live-2026-12-08` → `Copy-Item .env.backup-2026-12-08 .env -Force` → restart watchdog. חזרה ל-main: `git checkout main`.
- חזרה חלקית: MINTP_MODE=off / FAR_MODE=off / ATR15_MODE=off או POLL_SEC=5 ב-.env → restart.

## ⭐ חשוב להשוואה — 2026-12-08 — MINTP block + FAR/ATR15 shadow

- Commit: `3830579`
- שלושה פילטרי כניסה חיים (`filters_live.py` / `atr15.py`):
  - **MINTP** `MINTP_MODE=block`, `MINTP_USD=5` — דילוג אם `abs(tp−entry) ≤ 5` (לפני slip).
  - **FAR** `FAR_MODE=shadow`, `FAR_MAX_USD=5`, `FAR_COLORS=london,ny` — מרחק חתום מ־`broken_level`; shadow לוג בלבד.
  - **ATR15** `ATR15_MODE=shadow`, `ATR15_LO=13`, `ATR15_HI=18.7` — Wilder ATR(14) M15 מהמטמון (refresh בעלייה + housekeep על נר חדש).
- עמודות: `tp_dist`, `far_dist`, `shadow_far`, `atr15`, `shadow_atr15` (`sql/wick_filters_08-12.sql`).
- **לא** השתנו: slip gate, lot / `lot_mult`, נעילה 40/30, לוגיקת יציאה. אין קריאת Supabase/MT5 נוספת לפני `order_send`.
- **VPS:** להחיל SQL → להוסיף ל־`.env` את שבעת משתני הפילטר (כמו ב־`.env.example`) → `git pull` + restart watchdog/bot. ברירת MODE בקוד = `off` אם חסר ב־`.env`.
- **הועלה ל-VPS ב-8.12.2026 19:19 (ראו הערך העליון).**

## 2026-12-07 — TIMING_LOG + POLL_SEC=1 + MANAGE_SEC

- Commit: `f355e79`
- מדידת זמנים: `bot_events` `kind=timing` (סבב >1 שנ׳ או אחרי פתיחה) עם `fetch_new_ms` / `preopen_ms` / `order_ms` / `lock_ms` / `exit_sync_ms` / `other_ms` / `n_queries`. עמודות `bot_seen_at` / `bot_order_sent_at` / `bot_filled_at` ב־`wick_strategy`.
- `POLL_SEC` ברירת מחדל **1**; `MANAGE_SEC` ברירת מחדל **1** (נעילה/sync בנפרד; סבב ניהול מניב לכניסות אם הגיע tick).
- `HOUSEKEEP_SEC` ברירת מחדל **60**: gann / statics / orphans תמיד, גם בלי פוזיציה. `run_manage_cycle` = רק fetch_open + lock + sync.
- כשאין פוזיציות פתוחות: בכל שנייה רק שאילתת כניסות; housekeeping כל דקה.
- `bot_seen_at` / `bot_order_sent_at` נשמרים בזיכרון ונכתבים ב־UPDATE יחד עם fill (או עם skip/defer/fail) — בלי כתיבה לפני `order_send`.
- `mt5_disconnect` / `mt5_reconnect` ב־`bot_events`; `retcode=10018` Market closed — `mt5_error` + בלי retry (משאירים `copied_at`).
- **לא** השתנו: slip, לוט, 40/30, לוגיקת יציאה (מלבד 10018).
- **VPS:** `git pull` + restart watchdog/bot. אופציונלי ב־`.env`: `POLL_SEC=1`, `MANAGE_SEC=1`, `HOUSEKEEP_SEC=60`, `TIMING_LOG=1`. SQL: `sql/wick_bot_timing_columns.sql` (כבר הוחל על הפרויקט). חזרה: `POLL_SEC=5`.
- **הועלה ל-VPS בפועל ב-8.12.2026 19:19, יחד עם MINTP/FAR/ATR15 (ראו הערך העליון).**

## ⭐ גרסת ברירת מחדל (8.12.2026) — 2026-11-27 — לוג עמיד + 10029 + timeouts + bot_events (סעיף 9)

- **⭐ זו גרסת ברירת המחדל של 8.12.2026:** רצה בחי מ-27.11 עד 8.12.2026 19:19. HEAD ב-VPS היה `571fe39` (Record section 9 hash). תג `live-2026-12-08`. גיבוי `.env.backup-2026-12-08` (POLL_SEC=5, בלי פילטרים). לחזרה — ראו ערך 2026-12-08 19:19.
- Commit: `793d224`
- `safe_close_position`: retcode **10029** → `frozen_retry` (בלי `mt5_error`; retry בסבב הבא). 10036 נשאר `already_closed`.
- לוג ראשי: `logs/bot.log` (`TimedRotatingFileHandler`, חצות, 14 יום). `httpx`/`httpcore` → WARNING. שורת `===== Bot start … commit=… =====` + `Resume open trades: N`.
- טבלה `public.bot_events` + `bot_events.py` (תור ברקע). watchdog כותב `restart` עם `age=` / `StaleSec`.
- `watchdog.ps1`: stderr/stdout מתוארכים תחת `logs/` (לא דורס); סיבוב `bot_err.log` ישן לפני restart; ניקוי stderr >14 יום.
- Timeouts: `SUPABASE_TIMEOUT_SEC=10` (HTTP אמיתי). MT5 בלי threads — `MT5_SLOW_WARN_SEC=15` (WARNING בלבד). `bot_events` insert timeout 5s ברקע. `WARNING Slow cycle` אם סבב >`SLOW_CYCLE_SEC` (15).
- **לא** השתנו: slip, לימיט, 40/30, `lot_mult`, `PINE_EXIT_SYNC_SEC`.
- **VPS:** `git pull` + restart watchdog (כדי לטעון `watchdog.ps1` החדש). לוודא ש־`logs/` נוצר. אופציונלי ב־`.env`: `SUPABASE_TIMEOUT_SEC` / `MT5_SLOW_WARN_SEC` / `SLOW_CYCLE_SEC`. SQL כבר הוחל על הפרויקט (`sql/bot_events.sql`).

## ⭐ חשוב להשוואה — 2026-11-23 — preopen + PINE_EXIT_SYNC מהיר + סגירה בטוחה

- Commit: `f855981`
- **למה:** ב-23.11 הבוט פתח עסקאות שה-Pine כבר סיים (פער Pine −215$ מול MT5 −1,014$). גם היו ניסיונות סגירה כפולים (`10036`).
- `preopen.py` לפני פתיחה: רענון שורה + M1 מ־`entry_time+5m` (כולל נר נוכחי). דילוג סופי אם Pine closed / SL / TP / נעילה כבר עברה. `OPEN_LOCKED` עם SL=30%; אם `lock30` צפוף ל־`min_stop_distance` → סטופ מקורי ו־`manage_lock` בסבב הבא.
- `copied_at` רק בהחלטה סופית / פתיחה מוצלחת. דחיית slip / `max_open` / stops צפופים משאירה `null` ל־retry. claim מתאפס אם הפתיחה נכשלה. `fetch_new_signals` דורש `copied_at` null.
- `safe_close_position`: לא שולח אם הפוזיציה חסרה; `10036` = כבר סגור (בלי `mt5_error`); נעילה בזיכרון לפי טיקט.
- `PINE_EXIT_SYNC_SEC` ברירת מחדל **3** מ־`updated_at` (היה 10 קבוע).
- שערי slip **לא** השתנו בקוד (ברירת מחדל עדיין 0.20). ב־VPS נשאר `MAX_SLIP_STOP_FRAC=0.50` כמו שכבר מוגדר.
- **VPS:** `git pull` + restart watchdog/bot. ביום הראשון: `PREOPEN_MODE=shadow` ב־`.env` (לוג בלי חסימה). אחרי בדיקת `PreOpen … SKIP_*` בלוג → `block`. אופציונלי: `PINE_EXIT_SYNC_SEC=3`.

## 2026-11-22 — watchdog.ps1 ב־UTF-8 עם BOM

- Commit: `bcd8ee9`
- PowerShell 5.1 בלי BOM קורא את המקף הארוך בסקריפט לפי קידוד המערכת, והפרסור נשבר (`string is missing the terminator` על `Watchdog error`).
- הקובץ נשמר עם BOM (`EF BB BF`). אין שינוי לוגיקה.
- **VPS:** `git pull`. אם ה-watchdog כבר רץ, אין חובה להפעיל מחדש בשביל הבוט; בהפעלה הבאה של `watchdog.ps1` השגיאה לא אמורה לחזור.

## ⭐ חשוב להשוואה — 2026-11-22 — lot_mult על wick_strategy

- Commit: `86b4036`
- **למה:** איתות שעבר את תנאי ההקטנה נפתח בלוט קטן יותר (`0.5` או `0.25`), בלי לשנות את `LOT_SIZE` ב־`.env`. בלי השדה הלוט נשאר מלא, כדי שאפשר להשוות מול תקופה של לוט קבוע.
- עמודה `wick_strategy.lot_mult` (`numeric`, ברירת מחדל 1, `0 < lot_mult <= 1`). שורות ישנות קיבלו 1.
- Webhook `weak-strategy-webhook` גרסה 7: בכניסה חסר/לא מספר → 1, אחרת תקרה 1 ורצפה 0.05. `lock` / `exit` / `usd_0_3` לא השתנו.
- בוט: `lot_mult.py` + פתיחה `normalize_volume(LOT_SIZE × lot_mult)`. לוג `Open … lot=… (LOT_SIZE=… × lot_mult=…)`, גם ב־DRY_RUN.
- נעילה, סנכרון ו־`active_filters()` לא השתנו.
- **VPS:** `git pull` ואז restart ל־watchdog/bot. ה־webhook כבר חי; עד הריסטארט הבוט הישן מתעלם מהעמודה ופותח לוט מלא. `LOT_SIZE` נשאר כמו שהוא. Pine v3.1 עדיין לא בקומיט הזה — התראה בלי `lot_mult` נשמרת כ־1.

## ⭐ חשוב להשוואה — 2026-11-22 — Cutover ל־wick_strategy (+60)
- Commit: `dea8c58`
- **פיתוח היום (בקצרה):** מעבר מפריצה ל־+60; נעילת 40/30 על M1 עם תיקון שעון־שרת; פילטרי בוט כבויים תמיד; סליפג׳ יחסי לגודל הסטופ. גרסת הפריצה נשארת ב־git לפני הקומיט.
- `TABLE=wick_strategy`, `MAGIC=260860` (נפרד מפריצה 260831)
- `active_filters()` תמיד `[]` — לא קורא `STRATEGY` מה־`.env`; מודולי `bot1_filters/` נשארים ולא נטענים
- עמודות `bot_lock_*` (SQL `wick_bot_lock_columns`); הוובהוק ממשיך לכתוב `lock_state`/`stop` ליומן בלבד
- נעילה **40/30**: זיהוי על M1 מ־`entry_time+5m`; `set_sl` באותו poll; אם המחיר כבר עבר את ה־30% → **סגירה בשוק** כ־lock
- `PINE_EXIT_SYNC`: יומן `closed` + פוזיציה פתוחה >10ש׳ → סגירה בשוק
- סליפג׳: `min(MAX_SLIP_USD=1.5, MAX_SLIP_STOP_FRAC=0.20 × |entry−stop|)`
- לוג עלייה: `wick table=wick_strategy magic=260860 filters=[]`
- `MAX_OPEN=6`, `LOCK_SL_FRAC=0.30`
- `statics.py` קורא מ־`wick_strategy` ל־`gold_statics`
- **תיקון M1:** `m1_bars_since` / `m1_open_at` ממירים UTC↔שעון שרת; ל־`copy_rates_range` נשלח datetime עם `tzinfo=UTC` (לא naive). לוג: `scan_from_utc` ≈ `first_bar_utc`
- **VPS:** לפני live — `DRY_RUN=1` ולוודא בלוג מציאת שורות + `mt5_error` עם `DRY_RUN would …`; לבדוק שאין פוזיציה פתוחה עם MAGIC 260831; אחרי pull להפעיל מחדש watchdog/bot

## 2026-09-21 — הפרדת יומן Pine משדות ביצוע MT5
- Commit: `493f4d6`
- מעקב עסקאות מועתקות: `mt5_ticket` + `mt5_closed_at` null + `date_idt` בתוך 7 ימים — **לא** לפי `status`
- בסגירת MT5 נכתבים רק: `mt5_close_price`, `mt5_closed_at` (UTC), `mt5_profit`, `mt5_exit_reason`
- הבוט **לא** נוגע ב־`status` / `exit` / `exit_reason` / `pips` / `usd_0_3` (Pine)
- נעילה: דילוג לפני clamp אם lock SL בצד הלא נכון של המחיר; clamp לא חוצה `mt5_fill_price`
- `deal.time` (שעון ברוקר) → UTC עם offset שעתי מ־`tick.time`, עם cache כשהטיק ישן
- Cutover: לפני 21/9 שורות עם `mt5_ticket` — שדות היומן עלולים להיות דרוסים ע״י MT5; אחרי התאריך — יומן = Pine, ברוקר = `mt5_*`

## 2026-09-20 — Watchdog: נתיב מלא + לוגים
- Commit: `c44b778`
- `$EntryScript` = נתיב מלא ל־`bot.py` (זיהוי תהליך)
- `Start-Bot` מפנה stdout/stderr ל־`bot_out.log` / `bot_err.log`
- `watchdog.local.ps1` רק למשתנים מקומיים (`$Python`, `$StaleSec`)

## 2026-09-19 — כלי resync + חיזוק נעילה + תיקון סנכרון סגירות
- Commits: `26a9945`, `8321a43`, `b2ed3af`
- `resync_week.py`: dry-run ברירת מחדל; `--apply` רק אחרי בדיקה — מחשב מחדש closes מ־MT5 deals
- נעילה / `set_sl`: רצפת `min_stop_distance×1.2`, דילוג בצד הלא נכון, `normalize_price`, לוג `sent_sl`+`retcode`, הדפסת `stops_level` בהפעלה
- סנכרון סגירות: `history_deals_get(position=ticket)` אחרי priming טווח; בלי התאמת `order==ticket`; אין סימון closed בלי OUT; ORPHAN בלוג; DEAL_REASON מתוקן (4=sl, 5=tp); `resolve_exit_reason` לפי מחיר מול stop/tp/lock

## 2026-09-13 — Heartbeat / watchdog / סטטיסטיקה / DRY_RUN חי
- Commits: `3be0e39`, `f3687ae`, `a37ad20`, `ef30886` (ואגריגציות מאותו יום)
- אחרי כל `run_cycle` נכתב `heartbeat.txt`; `watchdog.ps1` מפעיל מחדש אם heartbeat ישן
- חיזוק נתיב Python ל־watchdog; gitignore ל־`heartbeat.txt` / לוגים / `*.bak`
- `statics.py` → צבירה יומית ל־`gold_statics` (tp/sl/lock + רווח)
- פחות PATCH לסופבייס (רק אם profit/SL/TP השתנו); cache ל־Gann/statics אחרי שמירה
- ברירת מחדל `DRY_RUN=0` (פתיחות חיות)
- `israel_hours`: חלון צהריים עד `14:30` (במקום 14:00)

## ⭐ חשוב להשוואה — 2026-09-12 — נעילה 50/30 → 40/35
- זה השינוי שסומן במפורש להשוואת תקופות (לפני/אחרי).
- **לפני:** נגיעה ב־**50%** מ־`entry→tp` על נר M5 סגור → בנר הבא SL ל־**30%** (`none → pend → locked`)
- **אחרי (נוכחי):** נגיעה ב־**40%** → בנר הבא SL ל־**35%**
- נוסחה נשארת מ־`entry`+`tp` של הוובהוק (לא `mt5_fill_price`)
- קבצים: בעיקר `lock.py` (`LOCK_HIT_FRAC=0.4`, `LOCK_SL_FRAC=0.35`) + תיעוד STRATEGY/MEMORY/rule
- **איך להשוות אחר כך:** עסקאות/ימים לפני החלפה = התנהגות 50/30; אחריה = 40/35. אל תערבב מדדי lock/`usd_0_3` בין התקופות בלי לציין איזו נעילה הייתה פעילה.

## 2026-09-12 — פילטרים + נעילה מקומית ראשונה (50/30)
- נעילת **50/30** ראשונה בבוט (לפני ההחלפה ל־40/35 באותו יום / בסמוך)
- עמודות `lock_state` / `lock_sl` / `lock_pend_bar_time` / `orig_stop`
- פילטרים חדשים תחת `filters/`:
  - `israel_hours` — אין כניסות `[12:00,14:00)` ו־`[22:00,24:00)` IDT (עודכן אחר כך עד 14:30)
  - `london_after_ny` — מ־15:30 IDT חוסמים `color=london`
  - `us_holiday_next_day` — יום אחרי חג US, כניסות רק עד 10:00 IDT
  - `ny_open` — אין כניסות `[15:20,15:30)` IDT

## 2026-09-08 — העלאה ראשונה / בסיס VPS
- Commits: `cb72190`, merge `4251b76`, initial `12d0611`
- בוט העתקה: `gold_trades` → MT5 (market BUY/SELL)
- Poll + הגנות: `MAX_AGE_SEC`, `MAX_SLIP_USD`, `MAX_OPEN`, dry-run, claim על `copied_at`
- עמודות `mt5_*` למילוי/סגירה בלי לדרוס `entry` של היומן
- סשני MT5 ב־`sessions/` + reconnect
- (רקע מוקדם יותר בריפו/תיעוד: Gann, חיבור `.env` — לא בהכרח גל VPS נפרד מתועד)
