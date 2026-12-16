# פרומפט ל-Cursor: מדידת זמנים + POLL_SEC=1 (5.12.2026)

**איך להשתמש:** להעתיק את הבלוק שמתחת ל-Cursor (Agent mode). להעלות ל-VPS כשהשוק סגור (עד ראשון 23:00 שעון ישראל).

## מה כבר נבדק (Claude, 5.12.2026, מ-Supabase)
**עיכוב לפי שלב (מסגירת הנר):**

| תקופה | עסקאות | סגירת נר ← שורה בטבלה: חציון / p90 | שורה ← הבוט העתיק: חציון / p90 / מקס' |
|---|---|---|---|
| 23–30.11 | 204 | 6.8 / 13.4 שנ' | 5.5 / 14.6 / **184** שנ' |
| 1–4.12 | 109 | 7.1 / 11.2 שנ' | 4.9 / 6.8 / 21 שנ' |

**העיכובים הגדולים (מעל 30 שנ'):**
- **12 מקרים, כולם בין 23.11 ל-27.11.** מאז 28.11 אין אף מקרה כזה.
- **27.11, ‏15:00–16:00 UTC:** חמש כניסות עם עיכוב של 32–180 שנ'.
  - באותה שעה מופיעה השגיאה `retcode=10031 Request rejected due to absence of network connection`, כלומר מסוף ה-MT5 איבד את החיבור לברוקר.
  - טבלת `bot_events` עוד לא הייתה קיימת אז (נוצרה ב-17:31), כך שאין עליה פירוט נוסף.
- **27.11, ‏17:31–17:48:** חמש הפעלות מחדש (start) ב-17 דקות.
- **27.11, ‏17:59–18:07:** שישה `slow_cycle` של 16–59 שנ'.
- **27.11, ‏19:46–19:49:** "Market closed". זה היה יום אחרי חג ההודיה, והברוקר סגר מוקדם. הבוט ניסה לפתוח כל 7 שנ' במשך 3 דקות.
- **30.11 ו-3.12:** פעם אחת בכל יום `supabase timeout op=fetch_new_signals`.

**מסקנה:** העיכובים החריגים באו מבעיות חיבור ומהפעלות מחדש, לא מהבוט עצמו. בימים רגילים הבוט מוסיף כ-5 שנ'. מזה כ-2.5 שנ' הם המתנה ממוצעת לסבב הבא (`POLL_SEC=5`), ועוד כ-2.5 שנ' לא ידוע על מה הולכות. את זה המדידה צריכה לגלות.

---

## הפרומפט

```
משימה ב-xaubot (בוט wick, MAGIC 260860). שני חלקים. אסור לשנות לוגיקת מסחר, slip gate, lot, נעילה או יציאה.

חלק 1 — מדידת זמנים (לא משנה מסחר)
1. בכל סבב run_cycle למדוד משך כולל ולפרק לשלבים:
   fetch_new (שאילתת כניסות חדשות), preopen, order_send (כולל המתנה לביצוע),
   lock, pine_exit_sync, sync/close, other.
   - לכתוב ל-bot_events אירוע kind='timing' עבור: כל סבב שלקח יותר מ-1 שנ', וכל סבב שפתח עסקה (גם אם היה מהיר).
     data = {"total_ms":..,"fetch_new_ms":..,"preopen_ms":..,"order_ms":..,"lock_ms":..,"exit_sync_ms":..,"other_ms":..,"n_queries":..}
2. לכל כניסה לשמור 4 זמנים (עמודות חדשות ב-wick_strategy, ראו SQL למטה):
   bot_seen_at        — מתי הסבב ראה את השורה לראשונה
   bot_order_sent_at  — רגע לפני order_send
   bot_filled_at      — רגע אחרי שהביצוע חזר
   (created_at כבר קיים)
3. n_queries: כמה קריאות ל-Supabase יש בכל סבב, ואילו מהן רצות גם כשאין אות חדש.
4. כשל חיבור ל-MT5 (retcode 10031, ‏terminal_info().connected=False):
   - אירוע bot_events kind='mt5_disconnect' עם הזמן ומספר הניסיון,
   - ואירוע kind='mt5_reconnect' כשהחיבור חוזר, עם משך הניתוק בשניות.
5. "Market closed" (retcode 10018): במקום לנסות שוב כל 7 שנ' — לסמן את העסקה mt5_error ולא לנסות שוב.
   זה מקרה שבו אין טעם לנסות שוב, ואין צורך לשנות לוגיקה אחרת.
6. env: TIMING_LOG=1 (ברירת מחדל 1).

חלק 2 — POLL_SEC=1
1. לשנות את ברירת המחדל ל-POLL_SEC=1.
2. לוודא שהסבב קל:
   - שאילתת "כניסות חדשות" ראשונה בסבב, ושאילתה אחת בלבד.
   - אינדקס: create index if not exists wick_strategy_pending_idx on public.wick_strategy (created_at) where copied_at is null and mt5_ticket is null;
3. נעילות, pine_exit_sync ומעקב פוזיציות ירוצו בתדירות נפרדת: env MANAGE_SEC=1 (ברירת מחדל 1).
   אם סבב ניהול לוקח יותר מ-1 שנ', הוא לא יעכב את בדיקת הכניסות.
4. לוודא שאין עומס על Supabase. בכל שנייה צריכה לרוץ רק שאילתת "כניסות חדשות" אחת. כל השאר ירוץ רק כשיש פוזיציה פתוחה או אות חדש.

SQL להרצה לפני ההעלאה:
alter table public.wick_strategy add column if not exists bot_seen_at timestamptz;
alter table public.wick_strategy add column if not exists bot_order_sent_at timestamptz;
alter table public.wick_strategy add column if not exists bot_filled_at timestamptz;
create index if not exists wick_strategy_pending_idx on public.wick_strategy (created_at) where copied_at is null and mt5_ticket is null;

אחרי ההעלאה:
- לעדכן VPS_UPDATES.md (שורה: TIMING_LOG + POLL_SEC=1 + MANAGE_SEC, עם התאריך).
- דוח קצר: כמה שאילתות לסבב לפני/אחרי, ומה משך סבב ריק (בלי אות).
```

---

## בדיקות קבלה (Claude בודק מ-Supabase אחרי יום מסחר)
1. לכל כניסה חדשה `bot_seen_at`, ‏`bot_order_sent_at` ו-`bot_filled_at` מלאים.
2. `bot_seen_at − created_at`: חציון ≤ 1 שנ' (היום כ-5 שנ').
3. `bot_filled_at − bot_order_sent_at`: חציון ≤ 0.5 שנ'.
4. אירועי `timing` מראים איזה שלב לוקח הכי הרבה זמן.
5. אין שורות `mt5_error` חדשות, ואין עסקאות כפולות (אותו `entry_time` + צבע פעמיים).
6. **חזרה:** `POLL_SEC=5` ב-.env ו-restart.
