> **בארכיון 16.12, לא יושם, באישור יזן.** הוחלף ב-`pending/m5_bars_16-12.md` (טבלת נרות M5 שמכסה את כל שלוש הגרסאות).

# מפרט: נר האיתות M5 + G1/G2 בצל (14.12.2026)

**סטטוס:** ⏳ ממתין לביצוע (Cursor)
**בוט:** wick, ‏MAGIC 260860 (v3.2 בלייב)
**מצב:** **רישום ו־shadow בלבד.** אין חסימה, ואין שינוי בפתיחה או בניהול העסקה.
**קבצים:** מודול חדש `signal_bar.py`, שינוי קטן ב־`bot.py` (payload של ה־fill), SQL חדש `sql/signal_bar_14-12.sql`, טסט `test_signal_bar.py`.
**בסידור העבודה:** `pending/bot_execution_plan_25-11.md`, סעיף **3.15**.

---

## 1. למה

G1 ו־G2 הם חלק מחבילת BEST:
- **G2** נמצא ב־BEST של v3.2 ושל v3.5.
- **G1 ו־G2** נמצאים ב־BEST של 25/15/25.

שניהם מחושבים מנר ה־M5 של האיתות. הנר הזה לא נשמר בשום מקום: לא ב־`wick_strategy` ולא ב־`range_live`. לכן בדוח הלילי הם מסומנים "חסר נר M5", ואפשר לחשב אותם רק כשיזן מייצא M1 מ־MT5.

**המטרה:** הבוט רושם את הנר ואת ה־ATR של M5 ליד כל עסקה. כך אפשר לבדוק את G1/G2 בכל יום, בלי ייצוא.

**מגבלה:** זה מכסה רק את v3.2, כי הבוט לא קורא את טבלאות הצל של v3.5 ושל 25/15/25.

## 2. ההגדרות (בדיוק כמו בבק־טסט: `botML/scripts/daily_shadow.py`, ‏`best_stack.py`)

**נר האיתות:** נר ה־M5 של הברוקר שמתחיל ב־`entry_time` של השורה, כלומר `[entry_time, entry_time + 5 דקות)`. ‏`entry_time` הוא זמן הפתיחה של נר האיתות ב־Pine.

```
d          = +1 לונג, −1 שורט
lvl        = broken_level של השורה
sig_*      = open / high / low / close של נר האיתות (M5 של הברוקר)
atr14_m5   = ATR(14) Wilder של נרות M5 **שלפני** נר האיתות (לא כולל אותו)
sig_wick   = (lvl − sig_low)  אם לונג
             (sig_high − lvl) אם שורט          # כמה עמוק הפתיל חדר מעבר לרמה
sig_barR   = (sig_high − sig_low) / atr14_m5
ratio      = range_ratio (כבר מחושב היום ב־_range_tags)
atr15      = atr15 (כבר מחושב היום)

shadow_g1  = (sig_wick / atr15 >= 0.5) and (sig_wick / atr15 < 0.8) and (0.75 <= ratio < 1.0)
shadow_g2  = (sig_barR >= 2.3) and (0.5 <= ratio < 1.0)
```

- **ATR:** להשתמש ב־`atr15.true_ranges` וב־`atr15.wilder_atr` הקיימים, עם period=14, על לפחות 100 נרות M5 שלפני נר האיתות. הערך הוא ה־ATR של הנר האחרון **לפני** נר האיתות.
- **נתונים חסרים:** אם חסר `ratio` או `atr15`, השדה `shadow_g1` או `shadow_g2` המתאים יהיה `null`. ערכי הנר עצמם עדיין נשמרים.

## 3. מה הבוט עושה

1. **בלי עיכוב בכניסה:** שום קריאה ל־MT5 לפני `order_send`. החישוב קורה **אחרי** ה־fill, באותו מקום שבו נבנה היום ה־`payload` (ליד `_range_tags`).
2. **שליפת הנרות:** `mt5.copy_rates(symbol, 5, entry_ts − 130×5min, entry_ts + 5min)` (‏TIMEFRAME_M5 = 5, זמנים ב־UTC, כמו ב־`range_live`).
   - הנר שזמנו שווה ל־`entry_ts` הוא נר האיתות.
   - הנרות לפניו משמשים ל־ATR.
   - אם נר האיתות עוד לא סגור, או לא נמצא: כל השדות `null`, שורת `WARNING`, ולא מנסים שוב.
3. **כתיבה:** העמודות נכנסות לאותו `update_trade` של ה־fill. אם העמודות עוד לא קיימות (‏SQL לא רץ), מוציאים אותן מה־payload כמו שעושים היום עם `RANGE_TAG_KEYS`.
4. **לוג:**
   ```
   ShadowFilter g1g2 trade=<id> color=<..> dir=<..> bar=<HH:MM> o/h/l/c=<..> atr14_m5=<..> wick=<..> barR=<..> ratio=<..> g1=<0|1|none> g2=<0|1|none>
   ```
   ואירוע `bot_events` עם `kind=shadow_filter`, ‏`data={"filter":"g1g2", ...}` (אותם שדות).
5. **שורות שדולגו** (למשל חסימת MINTP): **רצוי** לרשום גם אותן. כך אפשר להשוות ל־Pine גם עסקאות שלא נפתחו. מותר לדלג אם זה מסבך את הקוד, אבל אז לכתוב את זה ב־`VPS_UPDATES.md`.
6. **שום דבר כאן לא זורק חריגה.** כל כשל מסתיים ב־`log.exception` והשדות נשארים `null`. העסקה ממשיכה כרגיל.

```sql
-- sql/signal_bar_14-12.sql
alter table public.wick_strategy add column if not exists sig_open numeric;
alter table public.wick_strategy add column if not exists sig_high numeric;
alter table public.wick_strategy add column if not exists sig_low numeric;
alter table public.wick_strategy add column if not exists sig_close numeric;
alter table public.wick_strategy add column if not exists atr14_m5 numeric;
alter table public.wick_strategy add column if not exists sig_wick numeric;
alter table public.wick_strategy add column if not exists sig_barR numeric;
alter table public.wick_strategy add column if not exists shadow_g1 boolean;
alter table public.wick_strategy add column if not exists shadow_g2 boolean;
```

## 4. `.env`

| משתנה | ברירת מחדל | משמעות |
|---|---|---|
| `SIGNAL_BAR_LOG` | `1` | `1` = לשלוף ולרשום. `0` = כבוי לגמרי (אין קריאה ל־MT5) |

אין `block`. הפעלה בפועל של G1/G2 בבוט, אם בכלל, תהיה רק במפרט נפרד אחרי החלטה ב־7.1.

## 5. טסטים (`test_signal_bar.py`, בלי MT5)

1. **לונג:** lvl=3700, נר o/h/l/c=3699/3706/3694/3705, ATR של M5=4.0, atr15=9, ratio=0.8:
   - sig_wick=6.0, ‏wick/atr15=0.667 → `g1=1`.
   - barR=12/4=3.0 → `g2=1`.
2. **שורט:** lvl=3700, נר 3701/3703/3690/3692 → sig_wick=3.0.
3. **ratio=0.45:** ‏`g2=0` גם כש־barR ≥ 2.3.
4. **ratio=None:** ‏`g1=None`, ‏`g2=None`, וערכי הנר נשמרים.
5. **ATR:** על רשימת נרות ידועה, התוצאה זהה ל־`atr15.wilder_atr` על ה־TR של הנרות שלפני נר האיתות בלבד.
6. **נר האיתות חסר:** כל השדות `None`, ואין חריגה.

## 6. בדיקות קבלה (אחרי יום מסחר)

1. בכל עסקה חדשה: `sig_high`, ‏`sig_low` ו־`atr14_m5` אינם null, ו־`sig_high ≥ sig_low`.
2. שורת `ShadowFilter g1g2` בלוג, אחת לכל עסקה.
3. **Claude בודק:** משווה 10 עסקאות לנרות M5 מייצוא MT5. ‏`sig_*` זהים, ו־`atr14_m5` בהפרש של עד ‎$0.05 מהחישוב של `daily_shadow.py`.
4. אין שינוי בזמני הפתיחה (`bot_order_sent_at − bot_seen_at`) לעומת היום שלפני ההעלאה.

## 7. חזרה לאחור

`SIGNAL_BAR_LOG=0` ב־`.env`, והפעלה מחדש. העמודות נשארות ריקות, ושום דבר אחר לא משתנה.

## 8. אחרי ההעלאה (Claude)

- `daily_shadow.py` ו־`month_all_live.py` קוראים קודם את `sig_*`, ‏`atr14_m5` ו־`shadow_g1/g2` מ־`wick_strategy`. רק כשאין ערכים, הם חוזרים ל־M1 מקובץ.
- בדוח הלילי, "חסר נר M5" נעלם עבור v3.2. עבור v3.5 ו־25/15/25 הוא נשאר.

---

## פרומפט ל־Cursor

```
Read specs/pending/signal_bar_g1g2_shadow_14-12.md and implement it exactly.

Scope:
- New module signal_bar.py with:
    fetch_signal_bar(mt5, symbol, entry_ts_utc) -> dict | None   # copy_rates M5, returns o/h/l/c of the bar
                                                                  # starting at entry_ts and atr14_m5 of the bars before it
    compute(direction, level, bar, atr14_m5, atr15, ratio) -> dict  # sig_wick, sig_barR, shadow_g1, shadow_g2
  Reuse atr15.true_ranges and atr15.wilder_atr (period 14). Never raise: catch, log.exception, return None / nulls.
- bot.py: after the fill, in the same place the payload gets _range_tags(...), add the signal-bar columns when
  SIGNAL_BAR_LOG=1 (default 1). No MT5 call before order_send. Add the new keys to the fallback pop list used when
  columns are missing (like RANGE_TAG_KEYS). Log one line "ShadowFilter g1g2 ..." and one bot_events row
  kind=shadow_filter, data.filter="g1g2". If simple, also do it on the skip paths (finalize_skip_signal extra=).
- sql/signal_bar_14-12.sql with the ALTER TABLE lines from the spec.
- test_signal_bar.py with the 6 cases in section 5 (no MT5, pure functions).
- Do not change entry/exit/lock logic, filters, or any existing column.
- Add an entry to VPS_UPDATES.md (what changed, .env key, rollback).
Commit only the files you changed (no `git add -A`; the "gold data" folder must stay out).
```
