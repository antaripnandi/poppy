# Voice typing

[Back to Poppy](../README.md)

Open **Settings → Voice typing**, enter a Groq or Gemini key, and enable the feature.

## Recording and shortcuts

The microphone next to the drawer’s other tools opens the **poppy** pill. Click the pill to start or finish
dictation. Recent words appear in a single line above it as captions arrive. The pill stays ready until you
close it from the drawer or choose **Hide Poppy** in its right-click menu. Drag it to move it, or use that menu
to reset its saved position.

For direct dictation into a field, focus the field and press **Ctrl+Alt+D** to start or finish.
Press **Ctrl+Alt+Shift+D** to cancel.

Hold **Ctrl+Alt+Space** to record and release the keys to finish. For **Edit Mode**, select text in a supported
editable field and press **Ctrl+Alt+Shift+E**. Speak an instruction such as “make this shorter” and press the
shortcut again. Poppy sends the selection and instruction to the editing provider, then checks the original
selection again before replacing it. When the selection changes, the pill offers to copy the rewrite.

**Continuation context** is off by default. Enable it alongside **Clean up dictation** in Voice typing to send
up to 200 characters before the caret as reference for the cleanup provider. Poppy only inserts the new dictation.

## Transcription and recovery

With **Live transcript** on and a Gemini key, Poppy streams to Gemini Transcribe Live while you speak and uses
that session’s final transcript. When live streaming is unavailable, the existing providers can show a preview
in chunks and transcribe captured audio at Stop. During a longer recording, Poppy can save progress at a pause
when Gemini confirms the closed segment. After a disconnect it replays audio from the last confirmed
pause, or from the beginning if the provider has yet to confirm one. Optional cleanup runs on the combined text.

If transcription fails, click **Retry transcription** in the pill or **Retry last recording** in the tray.
The pill shows recovered text for you to copy. **Discard recording**, starting another take, and quitting Poppy
release the saved audio. Recovery keeps one recording of up to 90 seconds in memory.

Choose **Mixed languages** under **Speech languages** if you switch languages in a recording. Poppy reuses
a completed live transcript and sends text for formatting. When a longer mixed-language transcript is dominated
by Bengali or Devanagari script, Poppy can check the original audio again before formatting. The Hindi, Bengali and English
and Hindi, Marathi and English options also give Gemini language hints. **Writing system > Roman letters** uses
phonetic spelling in the final text, including Hinglish and Banglish, while keeping the spoken language.
If the transcription comes back in a different script, Poppy can use Windows’ built-in transliteration.

Poppy keeps the new dictation on the clipboard after sending it to another app. Without a verified editable field,
Poppy can copy the result to the clipboard. If the clipboard holds an image,
files, or other rich content, the pill offers a **Copy** button so you decide when to replace it. Automatic
copies stay out of Windows clipboard history, while an explicit copy can appear there.

## Providers and privacy

One Groq key covers transcription and optional cleanup. [Gemini](https://aistudio.google.com/apikey)
can back up both steps, and [OpenRouter](https://openrouter.ai/keys) can back up cleanup with its free router.
Settings accepts up to 15 keys or imports a JSON file using [this blank template](../examples/dictation-keys.example.json).
**Check keys** checks all entered credentials against provider metadata endpoints. This checks access without
sending a recording or running inference, and shows individual results by key number.

Keep any populated file private. Poppy encrypts saved keys with Windows. Audio goes to the selected
transcription provider and cleanup sends the transcript to the chosen editor. Free limits apply to your
provider account or project. Poppy respects rate-limit cooldowns and uses another configured provider.
## Live conversation

In **Settings → Voice typing**, add a Gemini key and enable **Live conversation**. Enable **Actions shortcut** to press **Ctrl+Alt+A** once to start and again to hang up. You can also open **Actions** in the drawer and choose **Speak**. Say “hang up” to end the conversation by voice. Right-click the floating Poppy companion for mute, captions, sources, screen sharing, and **Companion position**. Pick a corner or say “Pin yourself to the top right.” Poppy remembers the corner. Choose **Follow pointer** or say “Follow my pointer again” to move with the pointer. The companion hides after six idle seconds and comes back when you speak. **Mute** closes microphone capture until you turn it back on.

Gemini receives microphone audio and sends back spoken audio throughout the active session. Google documents a free tier for [Gemini 3.8 Live](https://aistudio.google.com/docs/pricing#gemini-3.8-live). Quotas vary by project and free-tier data can be used to improve Google’s services. Poppy ends idle conversations at the configured timeout and caps sessions at 20 minutes. Dictation and Edit Mode have their own shortcuts.

Try “What’s the weather in Siliguri?”, “Open Windows Terminal,” or “Open Notepad and write ‘I’ll send the notes tomorrow.’” Follow up with “Change tomorrow to Friday.” The app checks the document again before revising it. Direct edits require a supported Windows edit control and a verified target. If Windows blocks foreground activation or the editor cannot be verified, Poppy reports the result.

Try “Delete this sentence” with the cursor in a sentence, “Close Notepad,” or “Move the mouse left.” For a Discord draft, open a conversation and say “Write hi.” Name the exact file and one of your Windows personal folders to recycle it, such as “Delete notes.txt from Downloads.” Poppy asks you to say “Confirm recycle” before moving that file.

Say “Look at my screen” to send Gemini one image of the active window. Say “Look at my entire display” to share the monitor that contains it. The caption chip shows when a view is shared. **Share screen area** lets you pick a smaller crop manually.

Try “What app am I using?”, “List the buttons in this window”, or “Read the text in this window.” Ask for the whole document to include off-screen text when the app exposes it through Windows accessibility. Window titles, controls, and document text are shared when requested.

Enable **Allow app control** in Voice typing, then start a new conversation. Say “Click the Settings button” to invoke a uniquely named control in the foreground app. For sensitive actions such as **Send** or **Delete**, Poppy names the control and asks you to say “Confirm click.” The original window and control must still match.

Try “Open Discord settings and go to Voice & Video.” Poppy can inspect the current controls, use one, and inspect the new view during the same request. A follow-up stays in the verified window. Say “Point at Settings” to move the real mouse. For a mouse click, Poppy checks that Windows identifies the same control at the click point.

For messengers that send with Enter, say “Press Enter” after Poppy writes a draft. Poppy verifies the same field, window, and draft text, even if you moved the caret. When a combined draft-and-send request asks for confirmation, you can say “Yes, send it.” The app decides whether Enter sends the message or adds a new line.

With app control on, try “Open a new tab”, “Switch to the next tab”, “Close the current tab”, or “Reopen the last closed tab” in a supported browser. You can also say “Open Notepad and then open a new tab” on a Windows version with tabbed Notepad.

Try “What windows are open?”, “What’s on my calendar today?”, “How much screen time today?”, or “What song is playing?”. For actions, try “Make a sticky note to bring my charger”, “Set Spotify volume to 30 percent”, “Lower brightness to 50 percent”, “Next track”, or “Reset my focus timer”. “Clean the copied link” removes tracking parameters on this PC and copies the cleaned URL. Per-app volume uses the Windows mixer for apps with an active audio session.

Enable **Remember Live conversation** to restore recent completed exchanges after hanging up or restarting. Poppy stores up to 32 exchanges as encrypted text on this PC and sends them to Gemini when a new call starts. Right-click the Live pill and choose **Clear saved conversation** to erase the local transcript and end the current call.

Add a [Tavily key](https://app.tavily.com/) under **Web research** for search and extraction with clickable sources. Windows encrypts the saved key. Without Tavily, Poppy requests Google Search grounding in the live session, subject to your Gemini project’s quota. Weather uses Open-Meteo and leaves the saved dashboard city alone.

Poppy tries Windows echo cancellation on the default audio devices. Enable **Interrupt with headphones** when wearing headphones to use that mode. If Windows echo cancellation is unavailable, Poppy prompts you to wait until it finishes speaking. Tab listing and activation depend on what the browser exposes to Windows accessibility.
