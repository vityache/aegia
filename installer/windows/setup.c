/* The window a new owner sees on Windows: three steps, a bar, and one button.
 *
 * The file carries Aegia and uv inside. It unpacks them into %USERPROFILE%\.aegia
 * and runs install/bring.py, which does the work and prints marks for this window.
 * No administrator is asked for and nothing outside that folder is written here.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <commctrl.h>
#include <shellapi.h>
#include <shlobj.h>
#include <uxtheme.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define ROOM 1024
#define LONG_ROOM 4096
enum { SAY_STEP = WM_APP + 1, SAY_PART, SAY_PAGE, SAY_STOP, SAY_DONE, SAY_READY };
enum { WORKING, PAGE, STOPPED, OVER };
enum { BUTTON = 100, REASON };

typedef struct {
    const wchar_t *window, *title, *step[3], *wait, *page_title, *page, *open, *stop_title, *go_on, *leave, *reason;
    const wchar_t *space, *net, *build, *old;
} Words;

static const Words RU = {
    L"Установка Эгиды", L"Готовлю Эгиду",
    {L"Готовлю файлы", L"Скачиваю нужные части", L"Собираю. Обычно это несколько минут"},
    L"Когда всё будет готово, в браузере откроется страница настройки.",
    L"Продолжайте в браузере", L"Страница настройки открыта в браузере. Это окно можно свернуть, оно закроется само.",
    L"Открыть страницу ещё раз", L"Установка остановилась", L"Продолжить", L"Прервать установку? Потом её можно продолжить с этого места.",
    L"Что случилось",
    L"На диске нужно около 4 ГБ свободного места. Освободите место и нажмите «Продолжить».",
    L"Не получилось скачать. Проверьте интернет и нажмите «Продолжить»: начинать заново не придётся.",
    L"Что-то пошло не так. Нажмите «Продолжить». Если не поможет, нажмите «Что случилось» и покажите открывшийся текст тому, кто разбирается в компьютерах.",
    L"Эгиде нужна Windows 10 (версия 1803) или новее."};
static const Words ES = {
    L"Instalación de Aegia", L"Preparando Aegia",
    {L"Preparando los archivos", L"Descargando lo necesario", L"Montándolo todo. Suele tardar unos minutos"},
    L"Cuando todo esté listo, se abrirá la página de configuración en el navegador.",
    L"Siga en el navegador", L"La página de configuración está abierta en el navegador. Puede minimizar esta ventana; se cerrará sola.",
    L"Abrir la página otra vez", L"La instalación se detuvo", L"Continuar", L"¿Interrumpir la instalación? Podrá continuarla desde este punto.",
    L"Qué ha pasado",
    L"Se necesitan unos 4 GB libres en el disco. Libere espacio y pulse «Continuar».",
    L"No se pudo descargar. Compruebe Internet y pulse «Continuar»: no habrá que empezar de nuevo.",
    L"Algo salió mal. Pulse «Continuar». Si no ayuda, pulse «Qué ha pasado» y enseñe el texto a alguien que entienda de ordenadores.",
    L"Aegia necesita Windows 10 (versión 1803) o posterior."};
static const Words EN = {
    L"Aegia setup", L"Getting Aegia ready",
    {L"Preparing the files", L"Downloading what she needs", L"Putting it together, usually a few minutes"},
    L"When everything is ready, the setup page will open in your browser.",
    L"Go on in your browser", L"The setup page is open in your browser. You can minimize this window; it will close by itself.",
    L"Open the page again", L"Setup stopped", L"Continue", L"Stop the setup? You can go on from this point later.",
    L"What happened",
    L"About 4 GB of free disk space is needed. Free some space and press Continue.",
    L"The download did not work. Check the internet and press Continue: you will not have to start over.",
    L"Something went wrong. Press Continue. If that does not help, press What happened and show the text to someone who knows computers.",
    L"Aegia needs Windows 10 (version 1803) or later."};

static const Words *say;
static HWND window, title, steps[3], bar, note, button, reason;
static HFONT large, normal, strong;
static HBRUSH paper;
static int now = WORKING, step_now;
static wchar_t home[ROOM], page_address[ROOM];
static volatile LONG child_id;

static int there(const wchar_t *name) {
    wchar_t path[ROOM];
    swprintf(path, ROOM, L"%ls\\%ls", home, name);
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

static void tell(UINT what, WPARAM value) { PostMessageW(window, what, value, 0); }

/* --- The work, outside the window's own thread */

static int write_inside(void) {
    HRSRC found = FindResourceW(NULL, L"PAYLOAD", (LPCWSTR)RT_RCDATA);
    HGLOBAL loaded = found ? LoadResource(NULL, found) : NULL;
    const char *bytes = loaded ? LockResource(loaded) : NULL;
    DWORD left = found ? SizeofResource(NULL, found) : 0, wrote;
    wchar_t path[ROOM];
    HANDLE file;
    if (!bytes) return 0;
    swprintf(path, ROOM, L"%ls\\setup.tgz", home);
    file = CreateFileW(path, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return 0;
    while (left) {
        if (!WriteFile(file, bytes, left > 1 << 20 ? 1 << 20 : left, &wrote, NULL) || !wrote) break;
        bytes += wrote;
        left -= wrote;
    }
    CloseHandle(file);
    return !left;
}

static void heard(const char *line) {
    if (!strncmp(line, "@step ", 6)) tell(SAY_STEP, (WPARAM)atoi(line + 6));
    else if (!strncmp(line, "@part ", 6)) tell(SAY_PART, (WPARAM)atoi(line + 6));
    else if (!strcmp(line, "@stop space")) tell(SAY_STOP, (WPARAM)say->space);
    else if (!strcmp(line, "@stop net")) tell(SAY_STOP, (WPARAM)say->net);
    else if (!strncmp(line, "@stop", 5)) tell(SAY_STOP, (WPARAM)say->build);
    else if (!strncmp(line, "@done", 5)) tell(SAY_DONE, 0);
    else if (!strncmp(line, "http://127.0.0.1:", 17)) {
        MultiByteToWideChar(CP_UTF8, 0, line, -1, page_address, ROOM);
        page_address[ROOM - 1] = 0;
        tell(SAY_PAGE, 0);
    }
}

/* Runs a program without a console of its own; its lines go to heard() and to setup-window.log. Returns its exit code, or -1. */
static int run(wchar_t *command) {
    SECURITY_ATTRIBUTES shared = {sizeof shared, NULL, TRUE};
    STARTUPINFOW start = {.cb = sizeof start};
    PROCESS_INFORMATION process;
    HANDLE ours, theirs, log, nothing;
    char piece[2048], line[LONG_ROOM];
    wchar_t path[ROOM];
    DWORD got, wrote, code = 1;
    size_t filled = 0;
    if (!CreatePipe(&ours, &theirs, &shared, 0)) return -1;
    SetHandleInformation(ours, HANDLE_FLAG_INHERIT, 0);
    nothing = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, &shared, OPEN_EXISTING, 0, NULL);
    start.dwFlags = STARTF_USESTDHANDLES;
    start.hStdInput = nothing;
    start.hStdOutput = start.hStdError = theirs;
    if (!CreateProcessW(NULL, command, NULL, NULL, TRUE, CREATE_NO_WINDOW, NULL, home, &start, &process)) {
        CloseHandle(ours);
        CloseHandle(theirs);
        CloseHandle(nothing);
        return -1;
    }
    InterlockedExchange(&child_id, (LONG)process.dwProcessId);
    CloseHandle(theirs);
    CloseHandle(nothing);
    swprintf(path, ROOM, L"%ls\\setup-window.log", home);
    log = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ, NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    while (ReadFile(ours, piece, sizeof piece, &got, NULL) && got) {
        int secret = 0;
        for (DWORD index = 0; index < got; index++) {
            char letter = piece[index];
            if (letter == '\r') continue;
            if (letter != '\n') {
                if (filled < sizeof line - 1) line[filled++] = letter;
                continue;
            }
            line[filled] = 0;
            heard(line);
            /* The address carries the one-time key of the page. */
            secret = !strncmp(line, "http", 4);
            if (log != INVALID_HANDLE_VALUE && !secret) {
                WriteFile(log, line, (DWORD)filled, &wrote, NULL);
                WriteFile(log, "\r\n", 2, &wrote, NULL);
            }
            filled = 0;
        }
    }
    WaitForSingleObject(process.hProcess, INFINITE);
    GetExitCodeProcess(process.hProcess, &code);
    InterlockedExchange(&child_id, 0);
    CloseHandle(process.hProcess);
    CloseHandle(process.hThread);
    CloseHandle(ours);
    if (log != INVALID_HANDLE_VALUE) CloseHandle(log);
    return (int)code;
}

static DWORD WINAPI work(void *unused) {
    wchar_t system[MAX_PATH], command[LONG_ROOM], path[ROOM];
    int code;
    (void)unused;
    GetSystemDirectoryW(system, MAX_PATH);
    swprintf(command, LONG_ROOM, L"%ls\\tar.exe", system);
    if (GetFileAttributesW(command) == INVALID_FILE_ATTRIBUTES) {
        tell(SAY_STOP, (WPARAM)say->old);
        return 0;
    }
    CreateDirectoryW(home, NULL);
    /* One put together by hand is left alone; one from this installer is updated, or brought back to the data she left. */
    if (!there(L"place.json") && !there(L".setup-unfinished") && (there(L"config.yaml") || there(L".env") || there(L"state.db"))) {
        tell(SAY_READY, 0);
        return 0;
    }
    tell(SAY_STEP, 1);
    if (!write_inside()) {
        tell(SAY_STOP, (WPARAM)say->space);
        return 0;
    }
    /* Short names and the current folder: this tar does not take every letter of a path. */
    swprintf(command, LONG_ROOM, L"\"%ls\\tar.exe\" -xzf setup.tgz", system);
    code = run(command);
    swprintf(path, ROOM, L"%ls\\setup.tgz", home);
    DeleteFileW(path);
    if (code) {
        tell(SAY_STOP, (WPARAM)say->build);
        return 0;
    }
    swprintf(path, ROOM, L"%ls\\bin\\uv.exe", home);
    SetEnvironmentVariableW(L"AEGIA_SETUP_UV", path);
    swprintf(command, LONG_ROOM, L"\"%ls\" run --quiet --no-project --no-config --python 3.14 \"%ls\\aegia-source\\install\\bring.py\"", path, home);
    swprintf(path, ROOM, L"%ls\\python", home);
    SetEnvironmentVariableW(L"UV_PYTHON_INSTALL_DIR", path);
    swprintf(path, ROOM, L"%ls\\uv-cache", home);
    SetEnvironmentVariableW(L"UV_CACHE_DIR", path);
    code = run(command);
    /* A reason that was told already stays on the screen. */
    if (code) tell(SAY_STOP, 0);
    else tell(SAY_DONE, 0);
    return 0;
}

static void begin(void) {
    HANDLE thread = CreateThread(NULL, 0, work, NULL, 0, NULL);
    if (thread) CloseHandle(thread);
}

static void put_away_child(void) {
    wchar_t system[MAX_PATH], command[LONG_ROOM];
    STARTUPINFOW start = {.cb = sizeof start};
    PROCESS_INFORMATION process;
    LONG id = child_id;
    if (!id) return;
    GetSystemDirectoryW(system, MAX_PATH);
    swprintf(command, LONG_ROOM, L"\"%ls\\taskkill.exe\" /T /F /PID %ld", system, id);
    if (CreateProcessW(NULL, command, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, NULL, &start, &process)) {
        WaitForSingleObject(process.hProcess, 10000);
        CloseHandle(process.hProcess);
        CloseHandle(process.hThread);
    }
}

/* The record of what went wrong, in Notepad: nobody has to look for a hidden folder. */
static int find_record(wchar_t *path) {
    swprintf(path, ROOM, L"%ls\\setup.log", home);
    if (GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES) return 1;
    swprintf(path, ROOM, L"%ls\\setup-window.log", home);
    return GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES;
}

static void show_record(void) {
    wchar_t path[ROOM], quoted[ROOM + 2];
    if (!find_record(path)) return;
    swprintf(quoted, ROOM + 2, L"\"%ls\"", path);
    ShellExecuteW(window, L"open", L"notepad.exe", quoted, NULL, SW_SHOWNORMAL);
}

/* Aegia is here already: the same double click opens the chat. */
static void open_chat(void) {
    wchar_t program[ROOM];
    swprintf(program, ROOM, L"%ls\\venv\\Scripts\\pythonw.exe", home);
    ShellExecuteW(NULL, L"open", program, L"-X utf8 -m aegia_plugin.chat", home, SW_SHOWNORMAL);
}

/* --- The window */

static int scaled(int size) { return MulDiv(size, (int)GetDpiForWindow(window), 96); }

static HFONT font(int size, int weight, const wchar_t *face) {
    return CreateFontW(-scaled(size), 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, face);
}

static void set_font(HWND control, HFONT which) { SendMessageW(control, WM_SETFONT, (WPARAM)which, TRUE); }

static void lay_out(void) {
    int left = scaled(36), wide = scaled(448);
    if (large) DeleteObject(large);
    if (normal) DeleteObject(normal);
    if (strong) DeleteObject(strong);
    large = font(28, FW_BOLD, L"Times New Roman");
    normal = font(16, FW_NORMAL, L"Arial");
    strong = font(16, FW_BOLD, L"Arial");
    MoveWindow(title, left, scaled(28), wide, scaled(38), TRUE);
    for (int index = 0; index < 3; index++) MoveWindow(steps[index], left, scaled(84 + 32 * index), wide, scaled(26), TRUE);
    MoveWindow(bar, left, scaled(192), wide, scaled(8), TRUE);
    MoveWindow(note, left, scaled(216), wide, scaled(72), TRUE);
    MoveWindow(button, left, scaled(296), scaled(260), scaled(40), TRUE);
    MoveWindow(reason, left + scaled(272), scaled(296), scaled(176), scaled(40), TRUE);
    set_font(title, large);
    set_font(note, normal);
    set_font(button, strong);
    set_font(reason, normal);
    for (int index = 0; index < 3; index++) set_font(steps[index], index + 1 == step_now ? strong : normal);
}

static void moving(int on) {
    LONG_PTR style = GetWindowLongPtrW(bar, GWL_STYLE);
    SetWindowLongPtrW(bar, GWL_STYLE, on ? style | PBS_MARQUEE : style & ~PBS_MARQUEE);
    SendMessageW(bar, PBM_SETMARQUEE, on, 30);
}

static void show_step(int number) {
    wchar_t text[ROOM];
    step_now = number;
    for (int index = 0; index < 3; index++) {
        swprintf(text, ROOM, L"%ls  %ls", index + 1 < number ? L"✓" : index + 1 == number ? L"●" : L"○", say->step[index]);
        SetWindowTextW(steps[index], text);
        set_font(steps[index], index + 1 == number ? strong : normal);
    }
    moving(1);
}

static void show_state(int state, const wchar_t *head, const wchar_t *text, const wchar_t *action) {
    wchar_t path[ROOM];
    now = state;
    SetWindowTextW(title, head);
    SetWindowTextW(note, text);
    ShowWindow(bar, state == WORKING ? SW_SHOW : SW_HIDE);
    if (action) SetWindowTextW(button, action);
    ShowWindow(button, action ? SW_SHOW : SW_HIDE);
    ShowWindow(reason, state == STOPPED && action && find_record(path) ? SW_SHOW : SW_HIDE);
    if (action) SetFocus(button);
}

static HWND control(const wchar_t *kind, DWORD style, int id) {
    return CreateWindowExW(0, kind, L"", WS_CHILD | style, 0, 0, 10, 10, window, (HMENU)(INT_PTR)id, GetModuleHandleW(NULL), NULL);
}

static LRESULT CALLBACK handle(HWND hwnd, UINT message, WPARAM wide, LPARAM lng) {
    switch (message) {
    case WM_CREATE:
        window = hwnd;
        title = control(L"STATIC", WS_VISIBLE | SS_NOPREFIX, 0);
        for (int index = 0; index < 3; index++) steps[index] = control(L"STATIC", WS_VISIBLE | SS_NOPREFIX, 0);
        bar = control(PROGRESS_CLASSW, WS_VISIBLE | PBS_SMOOTH, 0);
        /* Windows paints a themed bar green whatever it is told. */
        SetWindowTheme(bar, L"", L"");
        SendMessageW(bar, PBM_SETBARCOLOR, 0, RGB(27, 29, 33));
        SendMessageW(bar, PBM_SETBKCOLOR, 0, RGB(255, 246, 230));
        note = control(L"STATIC", WS_VISIBLE | SS_NOPREFIX, 0);
        button = control(L"BUTTON", WS_TABSTOP | BS_DEFPUSHBUTTON, BUTTON);
        reason = control(L"BUTTON", WS_TABSTOP, REASON);
        SetWindowTextW(reason, say->reason);
        lay_out();
        show_state(WORKING, say->title, say->wait, NULL);
        show_step(1);
        begin();
        return 0;
    case WM_DPICHANGED: {
        const RECT *place = (const RECT *)lng;
        SetWindowPos(hwnd, NULL, place->left, place->top, place->right - place->left, place->bottom - place->top, SWP_NOZORDER | SWP_NOACTIVATE);
        lay_out();
        return 0;
    }
    case WM_CTLCOLORSTATIC:
        SetBkMode((HDC)wide, TRANSPARENT);
        SetTextColor((HDC)wide, (HWND)lng == note ? RGB(77, 74, 69) : RGB(27, 29, 33));
        return (LRESULT)paper;
    case WM_COMMAND:
        if (LOWORD(wide) == REASON) {
            show_record();
            return 0;
        }
        if (LOWORD(wide) != BUTTON && LOWORD(wide) != IDOK) break;
        if (now == PAGE) ShellExecuteW(hwnd, L"open", page_address, NULL, NULL, SW_SHOWNORMAL);
        else if (now == STOPPED) {
            show_state(WORKING, say->title, say->wait, NULL);
            show_step(1);
            begin();
        }
        return 0;
    case SAY_STEP:
        show_step((int)wide);
        return 0;
    case SAY_PART:
        moving(0);
        SendMessageW(bar, PBM_SETPOS, wide, 0);
        /* What follows a whole download has no measure. */
        if (wide >= 100) moving(1);
        return 0;
    case SAY_PAGE:
        show_step(4);
        show_state(PAGE, say->page_title, say->page, say->open);
        return 0;
    case SAY_STOP:
        if (now == STOPPED && !wide) return 0;
        show_state(STOPPED, say->stop_title, wide ? (const wchar_t *)wide : step_now <= 2 ? say->net : say->build,
                   (const wchar_t *)wide == say->old ? NULL : say->go_on);
        return 0;
    case SAY_READY:
        open_chat();
        /* fall through */
    case SAY_DONE:
        now = OVER;
        DestroyWindow(hwnd);
        return 0;
    case WM_CLOSE:
        if (now == WORKING || now == PAGE) {
            if (MessageBoxW(hwnd, say->leave, say->window, MB_YESNO | MB_ICONQUESTION | MB_DEFBUTTON2) != IDYES) return 0;
            /* It may have finished while the question stood. */
            if (now != OVER) put_away_child();
        }
        DestroyWindow(hwnd);
        return 0;
    case WM_DESTROY:
        PostQuitMessage(0);
        return 0;
    }
    return DefWindowProcW(hwnd, message, wide, lng);
}

int WINAPI wWinMain(HINSTANCE self, HINSTANCE before, PWSTR line, int show) {
    INITCOMMONCONTROLSEX controls = {sizeof controls, ICC_PROGRESS_CLASS | ICC_STANDARD_CLASSES};
    WNDCLASSEXW kind = {.cbSize = sizeof kind};
    PWSTR profile = NULL;
    MSG message;
    HANDLE only;
    UINT dpi;
    RECT size = {0, 0, 0, 0};
    WORD language = PRIMARYLANGID(GetUserDefaultUILanguage());
    (void)before;
    (void)line;
    say = language == LANG_RUSSIAN ? &RU : language == LANG_SPANISH ? &ES : &EN;
    SetEnvironmentVariableW(L"AEGIA_SETUP_WINDOW", L"1");
    SetEnvironmentVariableW(L"AEGIA_SETUP_LANG", language == LANG_RUSSIAN ? L"ru" : language == LANG_SPANISH ? L"es" : L"en");
    SetEnvironmentVariableW(L"PYTHONUTF8", L"1");
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");
    if (FAILED(SHGetKnownFolderPath(&FOLDERID_Profile, 0, NULL, &profile))) return 1;
    swprintf(home, ROOM, L"%ls\\.aegia", profile);
    CoTaskMemFree(profile);
    /* A second double click shows the window that is already there. */
    only = CreateMutexW(NULL, FALSE, L"Local\\AegiaSetup");
    if (only && GetLastError() == ERROR_ALREADY_EXISTS) {
        HWND other = FindWindowW(L"AegiaSetup", NULL);
        if (other) {
            ShowWindow(other, SW_RESTORE);
            SetForegroundWindow(other);
        }
        return 0;
    }
    InitCommonControlsEx(&controls);
    paper = CreateSolidBrush(RGB(255, 255, 255));
    kind.lpfnWndProc = handle;
    kind.hInstance = self;
    kind.hIcon = LoadIconW(self, MAKEINTRESOURCEW(1));
    kind.hIconSm = kind.hIcon;
    kind.hCursor = LoadCursorW(NULL, (LPCWSTR)IDC_ARROW);
    kind.hbrBackground = paper;
    kind.lpszClassName = L"AegiaSetup";
    RegisterClassExW(&kind);
    dpi = GetDpiForSystem();
    size.right = MulDiv(520, (int)dpi, 96);
    size.bottom = MulDiv(364, (int)dpi, 96);
    AdjustWindowRectExForDpi(&size, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, FALSE, 0, dpi);
    if (!CreateWindowExW(0, kind.lpszClassName, say->window, WS_OVERLAPPED | WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, CW_USEDEFAULT, CW_USEDEFAULT,
                         size.right - size.left, size.bottom - size.top, NULL, NULL, self, NULL)) return 1;
    ShowWindow(window, show);
    while (GetMessageW(&message, NULL, 0, 0) > 0) {
        if (IsDialogMessageW(window, &message)) continue;
        TranslateMessage(&message);
        DispatchMessageW(&message);
    }
    return 0;
}
