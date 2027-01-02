mode: command
mode: dictation
-

^history search <user.text>$: user.voice_history_search(text)
^history day {user.voice_history_day}$: user.voice_history_day(voice_history_day)
^history day {user.voice_history_month} <number_small>$:
    user.voice_history_day("{voice_history_month}-{number_small}")
^history app <user.text>$: user.voice_history_app(text)
^history more$: user.voice_history_page(1)
^history back$: user.voice_history_page(-1)
^history copy <number_small>$: user.voice_history_copy(number_small)
^history delete these$: user.voice_history_delete()
^history delete confirm$: user.voice_history_delete_confirm()
^history close$: user.voice_history_close()
