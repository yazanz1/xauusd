# מפרט + פרומפט ל-Cursor: תיקון זיהוי ה-offset כשהשוק סגור (range_live + mt5_client) — 13.12.2026

**סטטוס:** ממתין לביצוע · **בוט:** wick, ‏MAGIC 260860 · **קבצים:** `mt5_client.py` (`resolve_server_utc_offset`, ‏`server_utc_offset`), ‏`range_live.py` (`_refresh_intraday`, כתיבת השורה)
**דחיפות:** בינונית. בזמן מסחר הכול מדויק; הבאג קורה רק כשהשוק סגור (הפסקה יומית + סוף שבוע). להעלות כשהשוק סגור.


> **אומת 16.12 00:50 (לפני העברה ל-Cursor):** הקוד הרלוונטי לא השתנה מאז `5181851` (‏`ca86a5c` של FeedGap לא נוגע בו). הבאג עדיין קורה: בהפסקה היומית של 14.12 נכתבו 4 שורות מזויפות 22:56–22:59 UTC (`last_bar_utc` מוזז בשעה, מחירים מועתקים מ-21:55–21:57, ואחת עם `v=null`). פתיחת 14.12 ו-15.12 תקינה (`server_day` ו-`day_open` נכונים).
> **למה חשוב יותר ממה שנראה:** אותו offset משמש גם את `m1_bars_since` (סריקת ה-40% בנעילה, ועכשיו גם FeedGap ו-3.12), ‏`copy_rates`, ‏`atr15`, ‏`preopen` ו-`deal_time_to_utc` (זמן סגירה). offset שגוי שנשמר לדיסק יכול להזיז את כל אלה בשעה אחרי restart.

---

## 1. מה נבדק (Claude, 13.12, מול ייצוא M1 של הברוקר)

**בזמן מסחר — מדויק לגמרי.** 10.12 ‏19:51–20:31 שרת (41 דקות חופפות לייצוא):
| שדה | range_live | חישוב מ-M1 של הברוקר |
|---|---|---|
| day_open | 3835.68 | 3835.68 |
| day_high / day_low | 3842.79 / 3714.8 | 3842.79 / 3714.8 |
| range_sofar | 127.99 | 127.99 |
| last_price (כל 41 הדקות) | 41/41 זהות | — |
| ON / IB | 88.57 / 52.3 | 88.57 / 52.3 |
| atr_d / adr_d / V | 105.312 / 114.734 / 105.312 | 105.312 / 114.734 / 105.312 (50 נרות D1) |
| ATR15 | 16.974 | 16.974 |

**כשהשוק סגור — שורות שגויות.** אחרי סגירת שישי 11.12 (נר אמיתי אחרון 21:56 UTC) נכתבו 60 שורות עד שבת 11:59 UTC:
כל שעה, בדקות ‎:54–:56, שלוש שורות עם `last_bar_utc` = ‎HH:54–HH:56 ומחירים שהם העתק של 21:54–21:56 (3729.74, 3731.53, 3731.31). אותו דבר בכל הפסקה יומית: 10.12 → שורות 22:54–22:56 UTC עם server_day של היום הקודם.

## 2. הסיבה

`resolve_server_utc_offset` מחשב את ה-offset כמספר שעות שלם ומסמן "fresh" אם `|tick_time − hours·3600 − now| ≤ 120` שנ'.
כשהטיק האחרון ישן (שוק סגור), פעם בשעה, בדקות שבהן הדקה של עכשיו קרובה לדקה של הטיק האחרון, יש offset שלם **אחר** שמקיים את התנאי
(למשל: טיק אחרון 23:56 שרת, עכשיו 22:55 UTC → offset ‎+1 נראה "fresh"). ואז:
- `server_utc_offset` מעדכן את ה-cache **ושומר אותו לדיסק** (`_save_server_offset`) — offset שגוי נשמר.
- `range_live._resolve_offset` רואה offset שהשתנה → מאפס את ה-caches → מושך שוב את אותם נרות ומתייג אותם בשעה אחרת → שורות מזויפות.
- בסוף שבוע זה חוזר כל שעה (‎+1, ‏0, ‎−1 … עד ‎−12), ולכן ה-offset השמור עכשיו כנראה שגוי.

**מה קורה ביום שני:** הטיק הטרי הראשון מחזיר ‎+2 → ה-caches מתאפסים ומתמלאים נכון. סביר שזה מתקן את עצמו תוך דקה, אבל בדקות הראשונות (ולכל קוד אחר שמשתמש ב-`deal_time_to_utc` עם ה-offset השמור) יכולה להיות שגיאה. **אחרי הפתיחה ביום שני לבדוק** (סעיף 5).

## 3. מה לתקן

1. **"fresh" רק אם הטיק באמת חדש:** לשמור את `tick_time` האחרון שנראה; טיק נחשב fresh רק אם `tick_time` **גדל** מאז הבדיקה הקודמת **וגם** מתאים ל-offset שלם בתוך 120 שנ'. טיק שלא זז = stale, תמיד.
2. **שינוי offset רק באישור כפול:** offset חדש (שונה מה-cache) נכנס רק אחרי 3 בדיקות fresh רצופות שמחזירות אותו ערך. כך גם מעבר שעון חורף/קיץ עובר, ורעש לא.
3. **לא לשמור לדיסק offset שלא עבר את (1)+(2).**
4. **range_live:** לא לכתוב שורה אם לא הגיע נר סגור חדש (`last_bar_utc` לא השתנה מאז השורה הקודמת). אין נרות → אין שורה.
5. לוג: `Server UTC offset change rejected (stale tick)` ברמת debug, ו-info רק כשהשינוי מאושר.

## 4. בדיקות (unit)
- טיק ישן (23:56 שרת), עכשיו 22:55 / 23:55 / 00:55 UTC → offset נשאר ‎+2, `fresh=False`.
- טיקים טריים עם offset ‎+3 שלוש פעמים ברציפות → משתנה ל-‎+3; פעם אחת בלבד → לא משתנה.
- `_refresh_intraday` בלי נרות חדשים → לא נכתבת שורה.
- כל הבדיקות הקיימות (`test_range_live.py`, ‏`test_filters_live.py`, ‏`test_section_9.py`) עוברות.

## 5. קבלה אחרי העלייה (Claude בודק מ-Supabase)
- אין שורות ב-`range_live` בין 21:58 UTC שישי ל-22:59 UTC ראשון, ואין שורות בהפסקה היומית.
- השורה הראשונה של יום שני: `server_day` = יום שני, `day_open` = פתיחת נר ה-M1 הראשון, ‏V מחושב מנרות עד שישי.
- מול ייצוא M1: ‏day_high/low/last זהים בכל דקה (כמו ב-10.12).

## 6. חזרה
`git revert` לקומיט + restart. אין שינוי SQL.

---

## פרומפט ל-Cursor (להעתיק)

```
Fix server-offset detection when the market is closed. Read specs/pending/range_live_offset_fix_13-12.md first.

1) mt5_client.resolve_server_utc_offset / MT5Client.server_utc_offset:
   - Keep the last seen tick_time per symbol. A tick is "fresh" only if tick_time increased since the previous call
     AND it matches a whole-hour offset within 120 s (current rule). An unchanged tick_time is always stale.
   - A new offset (different from the cached one) is accepted only after 3 consecutive fresh calls return the same value.
     Until then keep and return the cached offset. Never call _save_server_offset for an unaccepted value.
   - Log rejected changes at debug, accepted changes at info.
2) range_live:
   - Do not write a range_live row when no new closed M1 bar arrived since the last written row (last_bar_utc unchanged).
3) Tests (pytest): stale tick at 23:56 server with now = 22:55 / 23:55 / 00:55 UTC keeps +2; three fresh +3 ticks switch
   to +3, one does not; no row when no new bar. All existing tests must pass.
Do not change lock logic, filters, slip gate, lot size or any trading behaviour. Keep FeedGap (ca86a5c) untouched.
Show me the diff before committing. Commit only mt5_client.py, range_live.py and the test files you changed. Never git add -A.
```
