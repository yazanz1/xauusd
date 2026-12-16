# פרומפט ל-Cursor: נעילה לפי Pine כשהבוט לא נעל (שלב 3.12, פער #5) — 08-12, עודכן 16.12

> **עדכון 16.12 00:45 (אחרי `ca86a5c`, 3.4 FeedGap):** `_m1_hit_40` מחזיר עכשיו `(hit, bars)`. ב־`manage_lock` כבר יש `hit, bars = _m1_hit_40(...)` ואחריו `_emit_feedgap_lock(...)`. ה־fallback של 3.12 נכנס **אחרי** `_emit_feedgap_lock` ובמקום `if not hit: return trade`: אם `not hit` וגם `trade.get('lock_state')=='locked'` → `_try_set_lock_sl(...)` עם `bot_lock_source='pine'`; אחרת `return trade`.


## עדכון 16.12.2026 (Claude) — הבעיה ממשיכה
מ-23.11 עד 15.12: **17 עסקאות** עם `lock_state=locked` אצל Pine ו-`bot_lock_state=none` בבוט. ‏Pine ‏+1,808 / ‏MT5 ‏+1,230 → **פער ‎−578$** (היה ‎−359 ב-8.12).
מקרים חדשים מאז 8.12: ‏8.12 18:40 NY (‏`mobile`, ‎−84 מול ‎+116), ‏9.12 16:45 צהוב (‏tp, ‏+232 מול ‏+305), ‏9.12 21:10 NY (‏`expert`, ‎−91 מול ‏+95), ‏10.12 21:55 NY (‏tp, ‏+335 מול ‏+104), ‏15.12 18:50 צהוב (‏`expert`, ‏+10 מול ‏+92).
הקוד נבדק מול `lock.py` הנוכחי (commit `52c1a4e`): ‏`manage_lock`, ‏`_m1_hit_40`, ‏`_try_set_lock_sl`, ‏`lock_sl_price` קיימים בשמות האלה, ו-`fetch_open_copied` קורא `select("*")` כך ש-`lock_state` מגיע בשורה. הפרומפט למטה בתוקף כמו שהוא.

## מה נבדק (Claude, 8.12.2026, מ-Supabase)
מ-23.11 עד 8.12: **12 עסקאות** שבהן Pine כתב `lock_state=locked` והבוט נשאר `bot_lock_state=none`. האחרונות: 2.12 (1), ‏4.12 (3).

| | Pine | MT5 |
|---|---|---|
| 11 עסקאות שנסגרו לפי אות היציאה של Pine (`expert`) | ‏+1,078 | ‏+972 |
| 27.11 NY שורט 16:55 — הנעילה לא הוצבה, חזר לסטופ המקורי (`sl`) | ‏+108 | **‎−145** |
| **סה"כ** | ‏+1,186 | ‏+827 (פער ‎−359) |

**למה זה קורה:** הבוט נועל רק כשנר M1 של הברוקר נוגע ב-40%. ‏Pine (v3.2) נועל לפי טיק בפיד של OANDA. כשהמחיר נוגע ב-40% רק ב-OANDA, או רק לרגע, Pine נועל והבוט לא. ב-`lock.py` כתוב במפורש שהבוט מתעלם מ-`lock_state` של ה-webhook.

**הסיכון:** רוב המקרים נגמרים בסדר, כי `PINE_EXIT_SYNC` סוגר כשה-Pine יוצא. אבל אם המחיר מתהפך מהר לפני האות, העסקה הולכת לסטופ המקורי במקום לקו הנעילה, כמו ב-27.11 (פער של ‎−253$ בעסקה אחת).

## הפרומפט

```
משימה ב-xaubot (בוט wick, MAGIC 260860): גיבוי נעילה לפי Pine. אסור לשנות slip gate, lot, lot_mult, את נוסחת 40/30, את זיהוי ה-M1 הקיים, או לוגיקת יציאה אחרת.

1. env (להוסיף ל-.env.example):
   PINE_LOCK_SYNC=1        # 0 = כבוי (התנהגות של היום)
   ברירת מחדל בקוד: 1.

2. lock.py, manage_lock:
   - הזיהוי הקיים נשאר ראשון ובלי שינוי. אחרי ca86a5c הקוד הוא: hit, bars = _m1_hit_40(...) ואז _emit_feedgap_lock(...).
     הגיבוי נכנס אחרי _emit_feedgap_lock, במקום "if not hit: return trade". לא לשנות את FeedGap.
   - אם hit הוא False, וגם PINE_LOCK_SYNC=1, וגם (trade.get("lock_state") or "").lower() == "locked"
     (העמודה של ה-webhook, שכבר מגיעה בשורה מ-fetch_open_copied):
       לוג INFO "LockFromPine ticket=<..> trade=<id> pine_lock_sl=<lock_sl> bot_lock_sl=<lock_sl_price(...)>"
       ולקרוא ל-_try_set_lock_sl(...) עם אותם פרמטרים כמו במקרה של hit.
   - מחיר הנעילה: lock_sl_price(direction, entry, tp) של הבוט (אותה נוסחה של 30%), לא lock_sl של Pine.
     את lock_sl של Pine רק לרשום בלוג ובאירוע.
   - _try_set_lock_sl כבר מטפל במקרה שהמחיר עבר את קו הנעילה (סגירה בשוק כ-lock) וב-clamp לברוקר. לא לשנות אותו.
   - לעדכן את ה-docstring בראש lock.py: "Webhook lock_state=locked is a fallback trigger when PINE_LOCK_SYNC=1".

3. רישום:
   - ב-payload של הנעילה להוסיף bot_lock_source = "m1" או "pine" (עמודה חדשה, אופציונלית — fallback אם חסרה).
   - באירוע bot_events של הנעילה (kind='lock' הקיים) להוסיף data.source = "m1" | "pine", ו-data.pine_lock_sl כשהמקור pine.

4. בלי קריאות חדשות: lock_state כבר בשורה; get_position ו-tick כבר נקראים ב-manage_lock / _try_set_lock_sl.

5. בדיקות (test_lock_pine_sync.py, עם mock ל-MT5):
   - _m1_hit_40=False, lock_state='locked', מחיר לפני קו הנעילה → set_sl לקו 30%, source=pine.
   - _m1_hit_40=False, lock_state='locked', מחיר כבר עבר את הקו → market close as lock, source=pine.
   - _m1_hit_40=False, lock_state='none' → כלום.
   - PINE_LOCK_SYNC=0 → כלום גם כש-lock_state='locked'.
   - _m1_hit_40=True → source=m1 (כמו היום).
   - test_section_9.py, test_filters_live.py, test_feedgap.py ו-test_server_offset.py עוברים.

6. SQL (sql/wick_bot_lock_source.sql):
   alter table public.wick_strategy add column if not exists bot_lock_source text;

7. docs: VPS_UPDATES.md (ערך חדש, ⭐ חשוב להשוואה), שורה ב-STRATEGY/MEMORY.
8. commit רק לקבצי המשימה, LF, בלי push. אסור git add -A. להראות diff.
```

**ב-VPS אחרי pull:** להוסיף ל-`.env` את `PINE_LOCK_SYNC=1`, ואז restart כשאין פוזיציה פתוחה. Claude מריץ את ה-SQL.

**בדיקה אחרי העלאה (Claude):**
- אין יותר עסקאות עם `lock_state=locked` ו-`bot_lock_state=none`.
- נעילות עם `bot_lock_source='pine'` מופיעות ב-`bot_events`, ובכל אחת הסטופ הוצב או שהעסקה נסגרה כ-lock.
- נבדוק את המספר: כמה נעילות `pine` לעומת `m1`, ואת הרווח שלהן ב-MT5 מול Pine.

**חזרה:** `PINE_LOCK_SYNC=0` ו-restart.
