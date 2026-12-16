# פרומפט ל-Cursor: פילטר IBLVL כ-shadow (שלב 3.11) — 08-12

> **עדכון 16.12 (לפני ההעלאה):** מאז 10.12 (`5181851`) הבוט כבר מחשב IB ב-`range_live.py` (נרות 16:30–17:29 שרת = 09:30–10:29 NY) וכותב `ib_range` לכל עסקה, וגם העמודה `ib_range` כבר קיימת. **לא לחשב IB שוב ולא להוסיף את העמודה `ib_range`.** לקחת את ה-IB מהמטמון של `range_live` (אותו ערך שנכתב ל-`ib_range`). מה שנשאר חדש: `lost_keys`, ‏`decide()`, העמודה `shadow_iblvl` והרישום. אחרי `ca86a5c` (FeedGap) לרשום את `ShadowFilter iblvl` אחרי שורת `FeedGap phase=entry`.

מפרט: `specs/pending/filter_iblvl_08-12.md`, סעיף 3. אפשר באותה העלאה כמו FAR / ATR15 / MINTP (אותה תבנית רישום).

```
משימה ב-xaubot (בוט wick, MAGIC 260860): פילטר IBLVL במצב shadow. אסור לשנות לוגיקת מסחר, slip gate, lot, נעילה או יציאה, ואסור להוסיף קריאת MT5/Supabase לפני order_send.

0. IB כבר מחושב ב-range_live.py ונכתב ל-ib_range. לא לחשב IB מחדש ולא להוסיף עמודת ib_range. להשתמש בערך מהמטמון של range_live ליום השרת הנוכחי (None לפני 10:30 NY או אם חסר).

1. env (להוסיף ל-.env.example): IBLVL_MODE=shadow (off|shadow|block), IBLVL_IB_MAX=20.0. ברירות מחדל בקוד: off, 20.0.

2. מודול חדש iblvl.py:
   - ib_for(server_date): מחזיר את ה-IB מ-range_live (סעיף 0).
   - lost_keys: dict {(server_date, color, direction, round(broken_level,2)): earliest_exit_time} של עסקאות Pine שנסגרו בהפסד היום
     (status='closed' and pips<0). מתעדכן בלולאת הניהול מהשורות שהבוט כבר קורא, או בשאילתה אחת לדקה. מתאפס ביום שרת חדש.
   - decide(trade): None אם entry_time < 10:30 NY של אותו יום או ib None;
     אחרת lost_before = key ב-lost_keys וגם exit_time שלו < entry_time של האיתות; would_block = lost_before and ib <= IBLVL_IB_MAX.
   - refresh() נקרא מלולאת הניהול (לא מ-open_signal).

3. bot.py, open_signal:
   - shadow: אחרי order_send מוצלח בלבד: d = iblvl.decide(trade) מהמטמונים.
   - block (להכין בלבד): לפני preopen_check, מהמטמונים; would_block → finalize_skip_signal(db, trade, f"iblvl ib={ib:.2f}") והחזרה.

4. רישום אחרי order_send באותו payload של bot_filled_at (בלי UPDATE נוסף):
   shadow_iblvl = would_block (None לפני 10:30 NY). להוסיף לרשימת העמודות האופציונליות.
   לוג INFO: "ShadowFilter iblvl trade=<id> color=<..> dir=<..> level=<..> ib=<..> lost_before=<0|1> would_block=<0|1>"
   bot_events.emit("INFO","shadow_filter",<הודעה>,trade_id=..,data={"filter":"iblvl","ib":..,"lost_before":0|1,"would_block":0|1,"ib_max":..})

5. לוג עלייה: iblvl_mode / ib_max בשורת "Bot started" וב-data של אירוע start.

6. בדיקות: decide() עם lost_keys סינתטי (לפני/אחרי 10:30, ib 18/22, הפסד שנסגר אחרי הכניסה → 0); ib None → None; test_section_9.py ו-test_feedgap.py עוברים.

7. docs: VPS_UPDATES.md, שורה ב-STRATEGY/MEMORY. sql/wick_iblvl_shadow_columns.sql:
   alter table public.wick_strategy add column if not exists shadow_iblvl boolean;

8. commit רק לקבצי המשימה, LF, בלי push. אסור git add -A. להראות diff.
```

**ב-VPS אחרי pull:** SQL, ‏`.env`: ‏`IBLVL_MODE=shadow`, ‏`IBLVL_IB_MAX=20.0`, ואז restart.

**בדיקה אחרי העלאה (Claude):** `shadow_iblvl` תואם לחישוב ישיר מהטבלה (`ib_range` + הפסד קודם על אותה רמה).
