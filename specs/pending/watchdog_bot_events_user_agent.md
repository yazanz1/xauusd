# מפרט: watchdog ← bot_events — User-Agent + אירוע restart בכל מסלול

**תאריך:** 27.11.2026
**סטטוס:** לביצוע
**קובץ:** `watchdog.ps1` בלבד. הבוט (`bot.py`) לא משתנה.
**קשור:** המשך לסעיף 9.2 ב-`bot_preopen_check_and_double_close.md`. סעיפים 1–9.4 שם בוצעו ועלו ל-VPS (commit `571fe39`).

---

## מצב בדיקות הקבלה של סעיף 9 (27.11)

| בדיקה | מצב |
|---|---|
| `===== Bot start ... commit=571fe39 =====` ב-`logs/bot.log` | ✅ תואם ל-git |
| `bot_events` עם `kind='start'` | ✅ כולל `commit`, `poll_sec`, `resume_open` |
| הלוג מצטבר בין הרצות + `Resume open trades: N` | ✅ 146→169 שורות, שתי שורות `Bot start` |
| רוטציית stdout/stderr | ✅ כל הרצה מקבלת `logs/stdout_<ts>.log` ו-`logs/stderr_<ts>.log` |
| מסלול heartbeat תקוע (`age`, `StaleSec` בשורה) | ✅ |
| אירוע `restart` בטבלה | ❌ שתי בעיות, ראו סעיפים 1 ו-2 |

---

## 1. באג: הכתיבה של ה-watchdog ל-Supabase נחסמת (User-Agent)

**מה קרה** (בדיקה עם `$StaleSec=1`):
```
17:47:31  Heartbeat stale or missing — restarting bot age=1.3s StaleSec=1
17:47:31  bot_events restart emit failed: {"message":"Forbidden use of secret API key in browser",
          "hint":"... Delete this secret API key immediately!"}
```

**הסיבה:** `Invoke-WebRequest` ו-`Invoke-RestMethod` ב-PowerShell שולחים User-Agent שמתחיל ב-`Mozilla/5.0` (`Mozilla/5.0 (Windows NT 10.0; ...) WindowsPowerShell/5.1.x`). Supabase מזהה `Mozilla` כבקשה מדפדפן, ומפתחות `sb_secret_*` חסומים מדפדפנים. הבוט עצמו לא נפגע, כי Python שולח User-Agent משלו, ולכן אירועי `start` נכנסים.

**התיקון:** בכל קריאה מ-`watchdog.ps1` ל-Supabase:
```powershell
-UserAgent "xaubot-watchdog/1.0"
```
או, אם הקריאה משתמשת ב-`-Headers`:
```powershell
"User-Agent" = "xaubot-watchdog/1.0"
```
בלי המילה `Mozilla` במחרוזת.

**הערה:** המפתח לא דלף. הוא נשלח רק מה-VPS ל-Supabase. אין צורך להחליף אותו בגלל ההודעה.

## 2. חסר: אירוע restart כשהתהליך נעלם

**מה קרה:** כשהבוט נהרג או קורס, ה-watchdog מזהה "התהליך חסר" והולך ישר ל-`Start-Bot`, בלי לעבור דרך `Restart-Bot`, וזו הפונקציה היחידה שכותבת אירוע. בבדיקה (kill ב-17:36) נרשם רק:
```
17:36:48  Rotated stderr -> ...
17:36:51  Starting bot: ...
```
אין שורת לוג על כך שהתהליך חסר, ואין אירוע בטבלה. **קריסה היא בדיוק המקרה שרוצים לראות מרחוק.**

**הנדרש:**
- במסלול "process missing", לפני `Start-Bot`:
  - שורה ב-`watchdog.log`: `Bot process missing — starting (age=<sec>)`.
  - אירוע ל-`bot_events`: `kind=restart`, `level=WARNING`, `data={reason:"process_missing", last_heartbeat_age:<sec>, exit_code:<אם ידוע>}`.
- במסלול `Restart-Bot` (heartbeat תקוע): להוסיף ל-`data` את `reason:"heartbeat_stale"`, בנוסף ל-`age` ו-`StaleSec` שכבר נכתבים.
- גם כאן: אם הכתיבה נכשלת, להמשיך. האירוע נשאר ב-`watchdog.log`, וה-watchdog לא נתקע.

## 3. מצב בדיקה בטוח: `-TestEmit`

**למה:** אימות עם `$StaleSec=1` הורג את הבוט כל ~30 שניות. אם עסקה נפתחת באמצע, היא לא מנוהלת, ואם שוכחים להחזיר ל-180 נוצרת לולאה. (ב-`$StaleSec=3` המסלול לא נורה באופן אמין: ה-heartbeat נכתב כל ~6 שניות, אז הגיל ברגע הבדיקה הוא בין 0 ל-6.)

**הנדרש:** פרמטר `-TestEmit` ל-`watchdog.ps1`, שכותב אירוע `restart` אחד ויוצא, בלי לגעת בבוט:
```
kind=restart, level=INFO, data={reason:"test"}
```
והתוצאה מודפסת למסך: `TestEmit ok` או `TestEmit failed: <error>`.

## 4. בדיקות קבלה

1. **כתיבה:** `.\watchdog.ps1 -TestEmit` ← `TestEmit ok`, ובטבלה יש אירוע `reason=test`. הבוט ממשיך לרוץ.
2. **process_missing:** כשאין עסקה פתוחה, לעצור את תהליך הבוט פעם אחת. ציפייה: שורת `Bot process missing` ב-`watchdog.log`, ואירוע `restart` עם `reason=process_missing` בטבלה, ואחריו אירוע `start`.
3. **heartbeat_stale** (אופציונלי, כשאין עסקה פתוחה): Suspend Process לבוט ב-Resource Monitor, ולחכות יותר מ-`StaleSec`. ציפייה: אירוע `restart` עם `reason=heartbeat_stale`, `age` ו-`StaleSec`. אם במקום זה בודקים עם `$StaleSec=1`: **להחזיר ל-180 מיד** אחרי האירוע הראשון.
4. ב-`watchdog.log` אין אף שורה `emit failed`.

## 5. אחרי ההעלאה
- לוודא שה-watchdog עצמו הופעל מחדש (הוא נטען פעם אחת בעלייה, ו-pull לבד לא מספיק).
- לוודא שרץ watchdog אחד בלבד, עם `stale=180s` בשורת `Watchdog started`.
- כשכל הבדיקות עוברות: להעביר את הקובץ הזה ל-`done`.
