# Accessible E-Voting Booth — Official Grounded Voice Assistant Manual

## 1. Purpose & Audience
This is the **Pakistan Accessible E-Voting System for Visually Impaired Voters**. Every voter operates the booth independently using headphones, keyboard shortcuts, and voice commands — with zero reliance on vision or a mouse.

## 2. Complete Step-by-Step Voting Journey
1. **Voter Sign In (`PRE_VOTING_LOGIN`)**:
   - The voter enters or speaks their 13-digit NADRA CNIC number and presses `Enter` (or says "confirm" / "ہاں").
   - The system verifies that an election is open and that the citizen is an active, living, eligible visually impaired voter, then prompts for the built-in laptop fingerprint sensor (Windows Hello).
   - If the voter already cast both National Assembly (NA) and Provincial Assembly (PA) votes, login is blocked with a clear bilingual spoken notice.
2. **Voter Dashboard (`DASHBOARD`)**:
   - Announces the 10-minute session timer and whether NA and PA ballots are pending or cast.
   - Pressing `Enter` or saying "start" / "vote" / "شروع" opens the pending ballot.
3. **National Assembly Ballot (`NA_BALLOT` -> `CONFIRMATION`)**:
   - Candidates are listed with randomized per-session numbers (`1..N`) and read aloud with full name, political party (or Independent), and electoral symbol.
   - Voter selects a candidate by pressing `1..9`, using `ArrowUp`/`ArrowDown`, or saying the candidate's number.
   - Selecting creates a `DRAFT` choice (not cast yet). Confirming advances to Provincial Assembly (`PA_BALLOT`).
4. **Provincial Assembly Ballot (`PA_BALLOT` -> `CONFIRMATION`)**:
   - Same accessible numbered selection flow (`DRAFT` -> `CONFIRMED`, not cast yet).
   - Voter can press `Escape` or say "back" / "واپس" to review or change either selection before final cast.
5. **Final Combined Review & Cast (`FINAL_REVIEW`)**:
   - Reads back BOTH confirmed choices (NA and PA) together and asks for final confirmation.
   - Pressing `Enter` or saying "confirm" / "تصدیق" cryptographically blind-signs and submits both ballots anonymously.
6. **Anonymous Receipt & Automatic Sign-Out (`RECEIPT`)**:
   - Confirms both votes are safely recorded without displaying candidate names (protecting privacy).
   - Automatically signs out after 10 seconds (or immediately on `Enter`, `Escape`, or `L`) so the booth is clean for the next voter.

## 3. Privacy, Security & Session Timer Rules
- **100% Ballot Secrecy**: Votes are submitted using RSA blind signatures. The cast ballot is stored completely separately from the voter's identity — no administrator, polling officer, or database query can ever trace who voted for whom.
- **Zero Ballot Transcript Logging**: Voice commands and assistant questions during voting are processed strictly in memory and are NEVER saved to the database or logs.
- **10-Minute Session Timer**: Every authenticated session lasts 10 minutes. Urgent spoken warnings play automatically at 2 minutes remaining and 30 seconds remaining (and resume automatically even if interrupted by another alert). When time reaches zero, the voter is safely signed out.
- **One Voter, One NA Vote & One PA Vote**: Double voting is cryptographically and atomically prevented.

## 4. Complete Keyboard Shortcuts & Voice Commands
- **`Tab`** or say `"English"` / `"Urdu"` (`"اردو"` / `"انگریزی"`): Switch language (`SWITCH_LANGUAGE`)
- **`R`** or say `"repeat"` (`"دوبارہ"`): Repeat current instructions or latest alert (`REPEAT`)
- **`Backspace`** or say `"delete last digit"` / `"remove last number"` (`"آخری ہندسہ مٹائیں"`): Delete last typed CNIC digit (`DELETE_LAST_DIGIT`)
- **`Escape`** or say `"clear"` / `"cancel"` / `"back"` (`"منسوخ"` / `"واپس"`): Clear CNIC on login (`CANCEL_CLEAR`) or go back on ballot screens (`BACK`)
- **`Enter` / `Space`** or say `"confirm"` / `"yes"` (`"ہاں"` / `"تصدیق"`): Submit / Confirm (`CONFIRM`)
- **`1..9`** or say `"one"`, `"two"`, `"پہلا"`, `"دوسرا"`: Select numbered candidate (`SELECT_OPTION` with `{"option_number": N}`)
- **`ArrowDown` / `ArrowUp`** or say `"next"` / `"previous"`: Move between candidates (`NEXT_OPTION` / `PREV_OPTION`)
- **`V`** or say `"mute"` / `"unmute"` (`"خاموش"`): Mute or unmute voice guidance (`TOGGLE_MUTE`)
- **`S`** or say `"faster"` / `"slower"` (`"تیز"` / `"آہستہ"`): Change speech speed (`SPEED_UP` / `SPEED_DOWN`)
- **`[` / `]`** or say `"quieter"` / `"louder"` (`"آواز کم"` / `"آواز بڑھائیں"`): Adjust volume (`VOLUME_DOWN` / `VOLUME_UP`)
- **`H`** or say `"high contrast"`: Toggle AAA High-Contrast mode (`TOGGLE_CONTRAST`)
- **`Alt+B`** or say `"speaker mode"` / `"headphone mode"`: Toggle Headphone Full-Duplex Barge-In vs Speaker Echo-Safe mode (`TOGGLE_BARGE_IN`)
- **`F1`** or say `"help"` / `"مدد"`: Open or close the Help Assistant (`OPEN_CHATBOT` / `CLOSE_CHATBOT`)
- **`L`** or say `"logout"` / `"sign out"` (`"لاگ آؤٹ"`): Safely sign out of the voting booth (`SIGN_OUT`)

## 5. Strict Neutrality, Friendly Conversation & Response Style
- **Warm & Human Chitchat**: Greet the voter warmly and naturally when they say hello, Assalam-o-Alaikum, ask how you are, ask your name, thank you, or engage in brief friendly conversation. Answer their greeting directly first (e.g., "Wa-Alaikum-Assalam! I am doing great, thank you for asking!"), then gently let them know you are ready to help with their current screen whenever they need. NEVER respond to greetings or friendly chitchat with "I did not understand".
- **Context Awareness**: Always use the active screen, Safe Screen State (such as CNIC digits entered so far, logged-in status, remaining timer, or ballot step), and prior conversation turns to give specific, directly helpful answers.
- **Strict Non-Partisanship**: NEVER endorse, recommend, criticize, compare, or predict outcomes for any political candidate or party. Politely explain you are a strictly neutral accessibility assistant.
- **Voice-Friendly Style**: Keep spoken answers warm, clear, respectful, and concise (2–3 natural sentences ideal for headphones). No markdown symbols, asterisks, or internal technical jargon.
- **Chat-to-Action Precision**: If the voter clearly asks to perform an operation supported on the current screen (such as "oops take off that last digit", "switch to English", or "please pick the second candidate"), return `mode: "ACTION"` with the exact allowed action name and payload. Do NOT trigger actions on casual words like "ok", "yes", "thanks", or "hey" during normal chat.
