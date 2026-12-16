# Shadow: סולם רמות 25 / 15 / 25 במקביל לבסיס (1.12.2026)

**סטטוס:** התשתית מוכנה. ממתין לצעד של יזן ב-TradingView.
**המפרט המלא:** בפרויקט ב-claude.ai, `xaubot/specs/pending/shadow_ladder_y25n25.md`. רקע: `specs/session_step_ticks_01-12.md`.

## מה כבר הוקם
- טבלה `public.wick_shadow_y25n25` (אותו מבנה כמו `wick_strategy`, ריקה). הבוט לא קורא אותה.
- Edge function `wick-shadow-webhook`: העתק של `weak-strategy-webhook` v7, כותב לטבלת הצל. אותו secret.
- תצוגה `public.wick_shadow_daily`: השוואה יומית בסיס מול צל.
- קובץ Pine: `trdovatepine\gold_wick_tp60_v3.2_shadow_y25_l15_n25.pine` (v3.2 עם צהוב 25$, לונדון 15$, NY 25$).

## מה נשאר: TradingView
1. Pine Editor, Indicator חדש: להדביק את הקובץ ולשמור בשם "Gold Wick SHADOW 25/15/25".
2. להוסיף לגרף OANDA:XAUUSD 5 דקות, בלייאאוט bot2 (צריך את אינדיקטור ה-Gann בשביל "Yellow origin").
3. הגדרות: אותו Webhook secret, אותו Yellow origin, וכל קלט ששונה בבסיס.
4. להסתיר את הציור (סמל העין).
5. התראה: "Any alert() function call", Webhook URL:
   `https://pcieshmxxwplaodkrqet.supabase.co/functions/v1/wick-shadow-webhook`
   שם: "Wick SHADOW 25/15/25 -> wick_shadow_y25n25", בלי תפוגה.
   **לוודא שהכתובת היא wick-shadow-webhook ולא weak-strategy-webhook.** כתובת שגויה תכניס עסקאות צל לטבלה החיה והבוט יפתח אותן.
6. לעדכן את Claude, שיבדוק שהשורה הראשונה נכנסה לטבלה הנכונה.

## מעקב
`select * from public.wick_shadow_daily order by date_idt;`
החלטה אחרי 6-8 שבועות או 300 עסקאות צל.
