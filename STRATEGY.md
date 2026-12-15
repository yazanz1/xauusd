# אסטרטגיית xaubot

עודכן לאחרונה: 2026-12-10

בוט העתקה: קורא איתותים מ-Supabase ופותח אותם בחשבון MT5 (מקומי או VPS).  
הבוט **לא** מייצר איתותים. האיתות נוצר במקור חיצוני (טבלת `wick_strategy` — אסטרטגיית ‎+60).  
MAGIC = `260860` (נפרד מפריצה `260831`).  
במקביל הוא מחשב כל יום מסחר רמות Gann (יומי / לונדון / NY) ושומר ב-`gann_levels` — בלי לפתוח מהן עסקאות.  
נעילת **40/30** מנוהלת **מקומית בבוט** בעמודות `bot_lock_*` — לא דרך `lock_state` של הוובהוק.  
`active_filters()` תמיד `[]` (מודולי `bot1_filters/` לא נטענים; `STRATEGY` ב־`.env` לא משפיע).  
פילטרי כניסה חיים נפרדים: **MINTP** / **FAR** / **ATR15** / **RANGEV** (`filters_live.py` + `atr15.py` + `range_live.py`) — ראו למטה.

## מקור האיתות

| שדה | ערך |
|---|---|
| פרויקט Supabase | `pcieshmxxwplaodkrqet` |
| URL | `https://pcieshmxxwplaodkrqet.supabase.co` |
| טבלה | `public.wick_strategy` |
| MAGIC | `260860` |
| חיבור | `SUPABASE_SERVICE_ROLE_KEY` (RLS דולק בלי מדיניות) |

עמודות איתות: `direction` (`long`/`short`), `entry`, `stop`, `tp`, `status` (`open`/`closed`), `lot_mult` (ברירת מחדל 1, בין 0 ל־1 לא כולל 0).  
עמודות ביצוע: `mt5_ticket`, `copied_at`, `mt5_error`, `mt5_fill_price`.  
עמודות נעילה **של הבוט**: `bot_lock_state` (`none`/`pend`/`locked`), `bot_lock_sl`, `bot_lock_pend_bar_time`, `bot_lock_source` (`m1`/`pine`), `orig_stop`.  
עמודות נעילה **של הוובהוק/Pine** (יומן בלבד): `lock_state`, `lock_sl`, `lock_pend_bar_time`, `stop` — הבוט לא קורא אותן ל־`set_sl`.  
עמודות תוצאה MT5: `mt5_close_price`, `mt5_closed_at`, `mt5_profit`, `mt5_exit_reason` (יומן Pine נשאר ב־`exit` / `pips` / `usd_0_3`).

צבעי איתות בטבלה (`yellow` / `london` / `ny`) מתאימים לאינדיקטורי Gann בפרויקט.  
במצב wick הבוט **לא** חוסם `london` אחרי 15:30 — זה ב־Pine.
## מתי סורקים

כל `POLL_SEC` שניות (ברירת מחדל **5**). סריקה ראשונה מיד בהפעלה.

## כניסה (פתיחה ב-MT5)

איתות חדש לסריקה = `status=open` ו־`mt5_ticket` null ו־`copied_at` null (דילוג סופי מסמן `copied_at`).

לפני פתיחה (סדר):
1. כיוון תקין + `stop`/`tp` קיימים
2. **MINTP** (`MINTP_MODE`, ברירת קוד `off`; VPS מומלץ `block`): אם `abs(tp−entry) ≤ MINTP_USD` (ברירת 5) → דילוג סופי `min_tp` + `tp_dist` באותו UPDATE. לפני slip/stops.
3. `active_filters()` — תמיד **רשימה ריקה** (מודולי `bot1_filters/` לא רצים)
4. גיל איתות ≤ `MAX_AGE_SEC` (ברירת מחדל 180) — תקרת בטיחות מ־`created_at`
5. מספר פוזיציות פתוחות של הבוט (MAGIC נוכחי) < `MAX_OPEN` (ברירת מחדל **6**)
6. סליפג' `|live - entry|` ≤ `min(MAX_SLIP_USD, MAX_SLIP_STOP_FRAC × |entry − stop|)` (ברירות מחדל 1.50 ו־0.20) — **לא השתנה**
7. מרחק SL/TP ≥ `trade_stops_level` של הברוקר
8. **FAR** (`FAR_MODE`, ברירת קוד `off`; VPS מומלץ `shadow`): `far_dist = d×(entry−broken_level)` (`d=+1` long / `−1` short). לצבעי `FAR_COLORS` (ברירת `london,ny`): אם `far_dist > FAR_MAX_USD` (5) ב־`block` → דילוג `far_close`. צהוב → לא נמדד (`null`). אחרי guards, לפני preopen. בלי קריאת Supabase/MT5 נוספת.
9. **ATR15** (`ATR15_MODE`, ברירת קוד `off`; VPS מומלץ `shadow`): Wilder ATR(14) על M15 סגורים מהמטמון בלבד (`atr15.get(entry_time)`). אם `ATR15_LO < atr ≤ ATR15_HI` (13 / 18.7) ב־`block` → דילוג `atr15_mid` (מוכן, לא מופעל ב־shadow). refresh בעלייה + housekeep כשנר M15 חדש — **לא** בלולאת כניסות/ניהול. ערך חסר → לא חוסם.
10. **RANGEV** (`RANGEV_MODE`, ברירת קוד `shadow`): `ratio = range_sofar / V` בסגירת נר האיתות (`entry_time` + 5 דק׳), מהמטמון של `range_live` בלבד. אם `RANGEV_LO ≤ ratio < RANGEV_HI` (0.75 / 1.25) ב־`block` → דילוג סופי `rangev ratio=..` עם עמודות `range_*`. אם המטמון עוד לא מגיע לסגירת הנר → לא חוסם, והחישוב נעשה אחרי ה־fill. בלי קריאת Supabase/MT5 לפני `order_send`.
11. `preopen_check` (`PREOPEN_CHECK=1`, מצב `PREOPEN_MODE=block|shadow`): רענון השורה + M1 מ־`entry_time+5m` (כולל נר הדקה הנוכחית). דילוג סופי אם Pine כבר closed / נגע SL / TP / עבר את נעילת 30% אחרי נגיעה ב־40%. אם נגע ב־40% והמחיר עדיין בצד הרווח → פתיחה עם SL=30% ו־`bot_lock_state=locked`; אם `lock30` קרוב למחיר מ־`min_stop_distance` → פתיחה עם הסטופ המקורי ו־`manage_lock` בסבב הבא. ב־`shadow` רק לוג. `copied_at` רק בדילוג סופי / פילטר / גיל / פתיחה מוצלחת — דחיית slip או `max_open` משאירה null ל־retry.
12. אם `DRY_RUN=1` — רק כתיבת מה היה נפתח ל-`mt5_error`, בלי פקודה ל-MT5

אחרי מילוי (באותו payload עם `bot_filled_at`): `tp_dist`, `far_dist`, `shadow_far`, `atr15`, `shadow_atr15`, וגם תיוג הטווח `range_server_day` / `range_calc_at` / `range_day_high` / `range_day_low` / `range_sofar` / `range_v` / `range_atr_d` / `range_adr_d` / `range_ratio` / `range_on` / `range_ib` / `shadow_rangev`. אם ATR היה None לפני send — מותר `atr15.refresh` פעם אחת אחרי fill; אותו דבר ל־`range_live.refresh_intraday` אם המטמון לא הגיע לסגירת נר האיתות. ב־`shadow`: לוג `ShadowFilter` + `bot_events` `shadow_filter` רק לשורות שנפתחו.

פתיחה חיה (`DRY_RUN=0`):
1. claim על `copied_at` (רק אם עוד null) — מונע כפילות
2. `long` → BUY בשוק, `short` → SELL בשוק (לא לימיט)
3. סימבול מ-`MT5_SYMBOL`, נפח = `normalize_volume(LOT_SIZE × lot_mult)`. חסר / לא תקין / 0 → 1. תקרה 1, רצפה 0.05. `LOT_SIZE` ב־`.env` לא משתנה.
4. SL מ-`stop` (או מנעילת 30% ב־`OPEN_LOCKED`), TP מ-`tp`
5. אחרי מילוי: `mt5_ticket`, `copied_at`, `mt5_fill_price` (לא דורסים את `entry` של היומן); ב־`OPEN_LOCKED` גם `bot_lock_state=locked` / `bot_lock_sl`
6. כשל פתיחה: `mt5_error`, איפוס `copied_at` לניסיון חוזר. דילוג preopen: `copied_at=now`, בלי טיקט, בלי retry

## פילטרים

**חיים (`filters_live.py` / `atr15.py`):** MINTP / FAR / ATR15 — מצבי `off|shadow|block` (ברירת קוד לכל MODE היא `off`). אין I/O לפני `order_send` מעבר ל־guards הקיימים; ATR מהמטמון בלבד.

**RANGEV + `range_live` (`range_live.py`):** טווח יומי חי מנתוני MT5 של הברוקר. יום = יום שרת (00:00 שרת = 17:00 ניו יורק).
- `V = min(atr_d, adr_d)`: Wilder ATR(14) ו־ADR(14) על נרות D1 סגורים שלפני היום (נר עם high−low ≤ 1.0 לא נספר). נטען בעלייה ובמעבר יום שרת.
- מטמון M1 מצטבר ליום השרת (נרות סגורים בלבד): high / low, ON (עד 16:30 שרת), IB (16:30–17:30 שרת; null לפני 17:30).
- `RANGE_LIVE=1` (ברירת מחדל): housekeep כותב שורה לדקה לטבלת `range_live` (upsert לפי `ts`).
- `RANGEV_MODE=shadow` (ברירת מחדל): `would_block` כאשר `RANGEV_LO ≤ range_sofar / V < RANGEV_HI` (0.75 / 1.25). רק רישום.
- חזרה: `RANGE_LIVE=0` + `RANGEV_MODE=off` → אין שום קריאה ל־`range_live` ואין עמודות `range_*`.

**`m5_bars` (רישום בלבד):** housekeep אחרי `range_live` כותב נרות M5 סגורים של הברוקר לטבלת `m5_bars` (`M5_BARS_LOG=1`, ברירת מחדל). המרה UTC כמו `m1_bars_since`. אין שינוי בפתיחה/ניהול/יציאה. חזרה: `M5_BARS_LOG=0`.

**`bot1_filters/`:** `active_filters()` מחזיר תמיד `[]` — מודולים בדיסק לשימוש עתידי / היסטוריה, ולא נטענים.

תיעוד/מעקב עסקאות נשאר ב־UTC; Gann לפי `Asia/Jerusalem`.

## נעילה 40/30 (מקומית בבוט, `bot_lock_*`)

בסיס לנוסחה: `entry` + `tp` **מהוובהוק** (לא `mt5_fill_price`). עמודת `stop` של הוובהוק לא משמשת ל־`set_sl`.

1. `bot_lock_state=none` — בכל poll בודקים נרות **M1** מ־`entry_time + 5 דקות` (כמו Pine: הנר שאחרי הכניסה). אם high/low נגע ב־40% מ־entry→tp → באותו סבב מנסים `set_sl` ל־30% (`LOCK_SL_FRAC`, ברירת מחדל 0.30) עם `bot_lock_source=m1`.
2. **גיבוי Pine** (`PINE_LOCK_SYNC=1`, ברירת מחדל): אם M1 לא נגע אבל webhook `lock_state=locked` → אותה `set_sl` ל־30% של הבוט (`bot_lock_source=pine`). את `lock_sl` של Pine רק ללוג/אירוע.
3. לפני `set_sl`: אם המחיר כבר עבר את רמת ה־30% (לונג `bid ≤ lockSL`, שורט `ask ≥ lockSL`) — **סגירה בשוק** כ־lock (`bot_lock_state=locked`, `mt5_exit_reason=lock`). אין "דילוג ונשארים none" במקרה הזה.
4. אם המחיר **עדיין** בצד הנכון של ה־30% אבל הברוקר דוחה רק בגלל `min_dist` — נשארים `none` ומנסים בסבב הבא. קלאמפ ≥ `min_stop_distance × 1.2` ולא חוצה `mt5_fill_price` כשאפשר להציב SL.
5. הצלחת `set_sl` → `bot_lock_state=locked`, `bot_lock_sl=…`. **לא** כותבים `stop` בטבלה (הוובהוק עלול לדרוס `stop`; הבוט משתמש ב־`orig_stop` / `bot_lock_sl`).
6. `locked` — אין שינוי נוסף; TP נשאר קבוע.
7. גיבוי יציאה: אם Pine כבר `status=closed` והפוזיציה עדיין פתוחה ב־MT5 מעל `PINE_EXIT_SYNC_SEC` (ברירת מחדל **3**) מ־`updated_at` → `PINE_EXIT_SYNC` סוגר בשוק (לא סוגר אם העסקה נפתחה לפני פחות מאותן שניות). לפני סגירה: בדיקה שהפוזיציה קיימת; `10036` / חסר = סנכרון מההיסטוריה בלי `mt5_error`.

בעליית הבוט נרשם ללוג `stops_level` של הסימבול (points ו־$).

סיווג סגירה ב־`mt5_exit_reason`: לפי מחיר מול `orig_stop` / `tp` / `bot_lock_sl`.  
באותו נר יעד+סטופ → בפיין סטופ קודם; ב־MT5 מי שנוגע קודם בזמן.

`LOCK_ENABLE=1` (ברירת מחדל). ב־`DRY_RUN` הנעילה מסומנת ב־`bot_lock_*` בלי `set_sl` אמיתי.

## סגירה (מ-MT5 חזרה ל-Supabase)

מעקב הבוט: `mt5_ticket` לא ריק, `mt5_closed_at` ריק, ו־`date_idt` ב־7 הימים האחרונים (שעון ישראל). לא לפי `status`.

כל סריקה, לכל שורה כזו:
- פתוחה ב-MT5 → עדכון `mt5_profit` רק אם השתנה (סף $0.01). בלי לגעת ב־`stop` / `tp` / `usd_0_3`
- נסגרה ב-MT5 → רק אם יש OUT deal עם `position_id` = הטיקט. נכתבים `mt5_close_price`, `mt5_closed_at` (UTC), `mt5_profit`, `mt5_exit_reason`
- `deal.time` הוא שעון שרת הברוקר. ממירים ל-UTC לפי הפרש שעות שלמות מול `tick.time`. טיק ישן (סוף שבוע) משתמש בהפרש האחרון שנשמר
- הבוט **לא** כותב `status`, `exit`, `exit_reason`, `pips`, `usd_0_3` — אלה של ה-Pine
- בלי פוזיציה ובלי OUT deal → לא נכתב `mt5_closed_at`
- יתום: פוזיציית MAGIC בלי שורה במעקב → לוג `ORPHAN` בלבד

סגירה רגילה מגיעה מ-SL/TP ב-MT5 (או ידני). חריגים יזומים של הבוט: (1) נעילה כשהמחיר כבר עבר את ה־30% → סגירה בשוק כ־lock; (2) `PINE_EXIT_SYNC` כשהיומן closed והפוזיציה עדיין פתוחה.  
בהתחברות/סריקה: אם Algo Trading כבוי — הבוט מדליק אותו אוטומטית.

### נקודת חיתוך — 2026-09-21

לפני התאריך הזה, בשורות עם `mt5_ticket`, השדות `exit` / `exit_reason` משקפים את MT5 (הבוט וה-resync דרסו את מה שה-Pine שלח). אי אפשר לשחזר את ערכי ה-Pine המקוריים שלהן.  
מהתאריך הזה: `exit` / `exit_reason` הם של ה-Pine. הביצוע בברוקר נמצא ב־`mt5_exit_reason`, `mt5_profit`, `mt5_closed_at`.  
שורות בלי `mt5_ticket` תמיד היו ותמיד יישארו של ה-Pine.

## Heartbeat + watchdog + לוג

סריקת **כניסות** כל `POLL_SEC` (ברירת מחדל **1** שנ׳); **ניהול** (נעילה / `PINE_EXIT_SYNC` / סנכרון) כל `MANAGE_SEC` (ברירת מחדל 1). סבב ניהול מניב לבדיקת כניסות אם הגיע tick. **Housekeep** (atr15 / `range_live` / `m5_bars` / Gann / `gold_statics` / orphans) כל `HOUSEKEEP_SEC` (ברירת מחדל 60), גם בלי פוזיציה. במנוחה — שאילתת אותות + housekeep לפי הטיימר.  
אחרי סבב הבוט כותב `heartbeat.txt` (חותמת UTC).  
`watchdog.ps1` בודק כל ~30 שניות: אם אין תהליך / הדופק ישן מ־90 שניות — מפעיל MT5 (אם צריך) ו־`python bot.py` מחדש.  
בשורת restart: `age=<sec>` ו־`StaleSec`; גם שורת `restart` ל־`bot_events` (אם יש מפתח ב־`.env`).  
`$BotDir` = תיקיית הסקריפט (`$PSScriptRoot`).  
`$EntryScript` = נתיב **מלא** ל־`bot.py` (לא יחסי).  
הלוג הראשי: `logs/bot.log` (`TimedRotatingFileHandler`, חצות, 14 ימים, append). בכל עלייה: `===== Bot start … commit=… =====` ו־`Resume open trades: N`.  
`Start-Bot` מפנה stdout/stderr לקבצים **מתוארכים** תחת `logs/` (`stderr_YYYY-MM-DD_HHMMSS.log`) — לא דורס לוג קודם. לפני restart מסובב גם `bot_err.log`/`bot_out.log` ישנים אם נשארו.  
אירועים חשובים (start/preopen/open/lock/close/pine_exit_sync/timing/slow_cycle/timeout/error/restart/mt5_disconnect/mt5_reconnect) נכתבים ל־`public.bot_events` בתור ברקע; ניקוי >30 יום בעלייה.  
`TIMING_LOG=1`: `kind=timing` אם סבב >1 שנ׳ או נפתחה עסקה; עמודות `bot_seen_at` / `bot_order_sent_at` / `bot_filled_at`.  
Timeouts: `SUPABASE_TIMEOUT_SEC` (10) אמיתי ל־HTTP; MT5 בלי threads — רק `WARNING` אם קריאה >`MT5_SLOW_WARN_SEC` (15). `SLOW_CYCLE_SEC` (15) → `WARNING Slow cycle`.  
`bot_events`: תור + thread, `put_nowait` (זריקה אם מלא), insert timeout 5s — הסבב הראשי לא מחכה.  
`safe_close_position`: 10036 = כבר סגור; 10029 = קפוא ליד SL — בלי `mt5_error`, retry בסבב הבא.  
פתיחה עם `retcode=10018` (Market closed): `mt5_error` + השארת `copied_at` (בלי retry).  
Python: `WATCHDOG_PYTHON` ב־`.env`, אחרת `.venv\Scripts\python.exe`.  
תיקונים מקומיים ל־VPS בלי להידרס ב־pull: `watchdog.local.ps1` — **רק משתנים** (`$Python`, `$StaleSec`).  
סדר בטוח: קודם לוודא ש־`heartbeat.txt` מתעדכן, ורק אז `$StaleSec = 180` ב־local.  
על VPS: משימת Scheduler אחת ב־**AtLogOn** בלבד.


## רמות Gann אוטומטיות

טבלה: `public.gann_levels` (ייחודי לפי `date_idt` + `session`).  
נוסחאות זהות ל-`gan.pine` / `londongan.pine` / `NYgan.pine`. תאריך מסחר לפי `Asia/Jerusalem`.  
הרמות **לא** פותחות עסקה.

## סטטיסטיקה יומית (`gold_statics`)

מודול [`statics.py`](statics.py). אחרי **00:05** שעון ישראל מסכם את **אתמול** (`date_idt`) מ־`wick_strategy` וכותב שורה אחת ל־`gold_statics`:

| שדה | משמעות |
|---|---|
| `trades_total` / `trades_closed` / `trades_open` | כמה עסקאות ביום |
| `count_tp` / `count_sl` / `count_lock` | כמה נסגרו ביעד / סטופ / נעילה |
| `count_other` | יציאות אחרות (manual וכו') |
| `profit_usd` | סכום `usd_0_3` (או `mt5_profit`) |
| `pips_total` | סכום פיפס |

פעם אחת ליום (upsert לפי `date_idt`). לא פותח עסקאות.

## מה האסטרטגיה עדיין לא עושה

- אין trailing רציף (רק קפיצת נעילה חד־פעמית ל־30%)
- אין חישוב לוט לפי סיכון
- סינון חדשות/שעות ב־Pine (במצב wick); לא בבוט
- רץ על Windows עם טרמינל MT5 פתוח (מומלץ VPS)

## הפעלה

```powershell
pip install -r requirements.txt
copy .env.example .env
```

ב-Supabase ל־wick: `sql/wick_bot_lock_columns.sql` (עמודות `bot_lock_*`).

ב-`.env`: Supabase + MT5. ברירת מחדל `DRY_RUN=0` (מסחר חי).

```powershell
# 1) Smoke: DRY_RUN — expect log to find wick_strategy rows and mt5_error "DRY_RUN would …"
#    Also confirm no leftover MAGIC 260831 breakout positions in MT5.
$env:DRY_RUN=1
python bot.py
# 2) Live
$env:DRY_RUN=0
python bot.py
```

## היסטוריית שינויים

יומן העלאות מפורט ל־VPS (תאריך + מה השתנה): [VPS_UPDATES.md](VPS_UPDATES.md).  
⭐ חשוב להשוואה: cutover ל־wick 40/30 + `bot_lock_*` (2026-11-22); וגם 50/30→40/35 (2026-09-12).

- **2026-12-10** — `range_live.py`: טווח יומי חי מ־MT5 (יום שרת, `V=min(ATR14, ADR14)` על D1, ON / IB) → שורה לדקה ב־`range_live` (`RANGE_LIVE=1`); תיוג `range_*` לכל עסקה שנפתחה; פילטר RANGEV (`shadow`, `0.75 ≤ range_sofar/V < 1.25`) אחרי ATR15 ולפני preopen, מהמטמון בלבד (חישוב אחרי fill אם המטמון לא מעודכן). בלי שינוי slip/lot/נעילה/יציאה/סדר הבדיקות; בלי Supabase/MT5 לפני `order_send`.
- **2026-12-07** — `POLL_SEC=1` + `MANAGE_SEC=1` + `HOUSEKEEP_SEC=60`; `TIMING_LOG` + עמודות `bot_*_at` (כתיבה אחרי fill / עם skip); `mt5_disconnect`/`reconnect`; 10018 בלי retry. בלי שינוי slip/לוט/40/30.
- **2026-11-27** — סעיף 9: `safe_close` מטפל ב־10029 כ־`frozen_retry` (בלי `mt5_error`). לוג עמיד ב־`logs/bot.log` + `bot_events` (תור/`put_nowait`/insert 5s); watchdog stderr מתוארך + `age=`/`StaleSec`. Timeout אמיתי רק ל־Supabase; MT5 — מדידת משך + WARNING בלי threads. `Slow cycle`; `Resume open trades`. בלי שינוי slip/לימיט/40/30/לוט.
- **2026-12-08** — פילטרי כניסה חיים: MINTP (`block`, ≤$5 TP) לפני slip; FAR (`shadow`, >$5 מ־`broken_level` ל־london/ny); ATR15 (`shadow`, mid-band 13–18.7 Wilder M15 מהמטמון). עמודות `tp_dist`/`far_dist`/`shadow_far`/`atr15`/`shadow_atr15`. בלי שינוי slip/lot/נעילה/יציאה; בלי Supabase/MT5 לפני `order_send`.
- **2026-12-16** — `m5_bars`: housekeep (אחרי `range_live`) כותב נרות M5 סגורים לטבלת `m5_bars` (`M5_BARS_LOG=1`). רישום בלבד — בלי שינוי פתיחה/נעילה/יציאה. SQL `m5_bars_16-12.sql`. חזרה: `M5_BARS_LOG=0`.
- **2026-12-16** — `PINE_LOCK_SYNC=1` (ברירת מחדל): אם M1 לא נגע ב־40% אבל webhook `lock_state=locked` → נעילה ל־30% של הבוט (`bot_lock_source=pine`); `bot_events.lock` עם `data.source`. SQL `wick_bot_lock_source.sql`.
- **2026-11-23** — `preopen_check` לפני פתיחה (דילוג אם Pine כבר סיים / נעילה עברה; `OPEN_LOCKED` עם SL=30%, או סטופ מקורי אם `lock30` צפוף ל־stops). `copied_at` רק בהחלטה סופית / פתיחה מוצלחת; slip/`max_open` משאירים null. `m1_bars_since` כולל נר נוכחי. סגירה בטוחה (`safe_close_position`). `PINE_EXIT_SYNC_SEC` ברירת מחדל 3 מ־`updated_at`. שערי slip לא השתנו (VPS: `MAX_SLIP_STOP_FRAC=0.50`).
- **2026-11-22** — `lot_mult`: הוובהוק שומר את השדה בכניסה (חסר → 1, אחרת תקרה 1 ורצפה 0.05). הבוט פותח `LOT_SIZE × lot_mult`. בלי השדה הלוט נשאר מלא. נעילה, סנכרון ו־`active_filters()` לא השתנו.
- **2026-11-22** — Cutover ל־`wick_strategy` (+60): `TABLE=wick_strategy`, `MAGIC=260860`, נעילה 40/30 מיידית על M1 מ־`entry_time+5m` בעמודות `bot_lock_*` (בלי לכתוב `stop`); אם המחיר כבר עבר את ה־30% → סגירה בשוק כ־lock; `PINE_EXIT_SYNC`; `MAX_OPEN=6`. `active_filters()` תמיד `[]` (לא תלוי ב־`STRATEGY`). סליפג׳: `min(MAX_SLIP_USD, MAX_SLIP_STOP_FRAC×|entry−stop|)` (ברירות 1.5 / 0.20). לוג עלייה: `wick table=… magic=… filters=[]`.
- **2026-11-22** — M1 rates: חלון שעון־שרת + `tzinfo=UTC` ל־`copy_rates_range` (לא naive); `bar.time` כ־UTC. לוג `scan_from_utc` / `first_bar_utc` / `last_bar_utc`. Clamp ל־fill רק אם fill לא עבר את raw_sl. `test_open_trade` MAGIC=260860.
- **2026-11-15 20:10 IDT** — תיקייה `filters/` → `bot1_filters/`. נוספו E `ny_midday`, F `one_per_bar`, G `min_rr` + `_mode.py`; context ב־`bot.py` (`created_at`, `same_bar_open`). ברירות: E/F=`shadow`, G=`off`.
- **2026-11-07 18:52 IDT** — `h1_ema_side` חובר ל־`active_filters()` (אחרון בשרשרת). ברירת מחדל `H1_EMA_MODE=shadow` (לוג בלבד); לחסימה אמיתית: `H1_EMA_MODE=block` ב־`.env`.
- **2026-11-07 18:34 IDT** — נוסף `filters/h1_ema_side.py` (EMA50 של H1, כניסה רק נגד הצד של המחיר). בסיס בקטסט 14/09–06/11: 762 עסקאות ‎−$2,564.53 → 313 מאושרות ‎+$1,886.14; הקבוצה שנחסמת הפסידה ב־8/8 שבועות.
- **2026-10-20** — `us_holiday_next_day`: לוח NYSE מלא בלי Columbus/Veterans; זיהוי לפי NY; `mt5_error` עם שם החג.
- **2026-09-21** — הפרדת יומן/ביצוע: הבוט עוקב 7 ימים לפי `mt5_ticket` + `mt5_closed_at` (לא `status`); כותב `mt5_exit_reason` ולא נוגע ב־`exit`/`exit_reason`/`usd_0_3`. נעילה: דילוג לפני קלאמפ אם SL בצד הלא נכון; קלאמפ לא חוצה `mt5_fill_price`. `deal.time` → UTC לפי offset שעתי, עם cache כשהטיק ישן.
- **2026-09-20** — Watchdog: `$EntryScript` נתיב מלא; redirect ל־`bot_out.log`/`bot_err.log` ב־Start-Bot; `watchdog.local.ps1` רק למשתנים.
- **2026-09-19** — נעילה: `normalize_price` (point grid) לפני set_sl; דילוג אם SL בצד הלא נכון של השוק; לוג `sent_sl`+`retcode`; רצפת stops×1.2.
- **2026-09-19** — סנכרון סגירות: `history_deals_get(position=ticket)` אחרי טעינת טווח היסטוריה; בלי `order==ticket`; לא לסמן closed בלי OUT; ORPHAN בלוג; מיפוי DEAL_REASON תוקן (4=sl,5=tp); `resolve_exit_reason` לפי מחיר מול stop/tp/lock.
- **2026-09-13** — Watchdog: `$PSScriptRoot`, `WATCHDOG_PYTHON` / `watchdog.local.ps1`; `.gitignore` ל־`heartbeat.txt` / `*.bak` / `*.log`.
- **2026-09-13** — Heartbeat: אחרי כל `run_cycle` נכתב `heartbeat.txt`; `watchdog.ps1` ל־VPS (`C:\bots\xauusd`).
- **2026-09-13** — פחות כתיבות לסופבייס: PATCH לפתוחות רק אם profit/SL/TP השתנו; cache ל־Gann/statics אחרי שמירה.
- **2026-09-13** — סטטיסטיקה יומית ל־`gold_statics` (`statics.py`): tp/sl/lock + רווח בסוף היום.
- **2026-09-13** — ברירת מחדל `DRY_RUN=0` (מסחר חי ופתיחת עסקאות).
- **2026-09-12** — נעילה עודכנה ל־40/35 (נגיעה ב־40% → SL ל־35% בנר הבא).
- **2026-09-13** — `israel_hours`: חלון צהריים עד `14:30` (במקום 14:00).
- **2026-09-12** — פילטר `ny_open`: אין כניסות ב־15:20–15:30 IDT בכל יום.
- **2026-09-12** — פילטר `us_holiday_next_day`: יום מסחר אחרי חג US — כניסות רק עד 10:00 IDT.
- **2026-09-12** — פילטר `london_after_ny`: מ־15:30 ישראל חוסמים כניסות `london` (מותרים yellow/ny).
- **2026-09-12** — פילטר `israel_hours`: אין כניסות ב־12:00–14:00 ו־22:00–00:00 (Asia/Jerusalem); מודול `filters/`.
- **2026-09-12** — נעילת 50/30 מקומית בבוט (`none→pend→locked`); `exit_reason=lock` + `pips`; עמודות `lock_*` / `orig_stop`.
- **2026-09-08** — סריקת poll מהירה; הגנות age/slip/max_open/dry-run/claim; עמודות `mt5_*` למילוי/סגירה בלי לדרוס entry של היומן.
- **2026-09-02** — סשן MT5 ב-`sessions/`; reconnect אוטומטי.
- **2026-09-01** — חיבור דרך פרטי `.env` / טרמינל.
- **2026-08-31** — Gann levels + גרסה ראשונה של העתקה.
