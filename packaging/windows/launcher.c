/* LibreFirma.exe: starts the bundled Python on the librefirma package.
 *
 * It embeds Python rather than running python.exe, so that Windows shows
 * LibreFirma's own name and icon in the taskbar and in "Open with".
 * The layout it expects, relative to this executable (in bin\):
 *
 *   ..\lib\python3.X\           standard library, site-packages\librefirma
 *   ..\lib\girepository-1.0\    typelibs
 *   ..\share\                   icons, GSettings schemas
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shlobj.h>
#include <Python.h>

static void set_env(const wchar_t *name, const wchar_t *root, const wchar_t *rel)
{
    wchar_t value[MAX_PATH * 2];
    _snwprintf(value, MAX_PATH * 2, L"%ls\\%ls", root, rel);
    value[MAX_PATH * 2 - 1] = 0;
    SetEnvironmentVariableW(name, value);
}

static int fail(PyStatus status)
{
    MessageBoxA(NULL, status.err_msg ? status.err_msg : "Python could not start",
                "LibreFirma", MB_ICONERROR);
    return 1;
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show)
{
    (void)inst; (void)prev; (void)cmdline; (void)show;

    /* Taskbar grouping and pinning under our own identity. */
    SetCurrentProcessExplicitAppUserModelID(L"io.github.chernowi.LibreFirma");

    wchar_t root[MAX_PATH];
    DWORD n = GetModuleFileNameW(NULL, root, MAX_PATH);
    if (n == 0 || n >= MAX_PATH)
        return 1;
    for (int i = 0; i < 2; i++) { /* strip \LibreFirma.exe, then \bin */
        wchar_t *slash = wcsrchr(root, L'\\');
        if (slash)
            *slash = 0;
    }

    set_env(L"GI_TYPELIB_PATH", root, L"lib\\girepository-1.0");
    set_env(L"XDG_DATA_DIRS", root, L"share");
    set_env(L"GSETTINGS_SCHEMA_DIR", root, L"share\\glib-2.0\\schemas");
    set_env(L"GDK_PIXBUF_MODULE_FILE", root, L"lib\\gdk-pixbuf-2.0\\2.10.0\\loaders.cache");
    set_env(L"OPENSSL_MODULES", root, L"lib\\ossl-modules");
    SetEnvironmentVariableW(L"GTK_EXE_PREFIX", root);
    SetEnvironmentVariableW(L"GTK_DATA_PREFIX", root);
    /* Never pick up another GTK's modules or a user's Python setup. */
    SetEnvironmentVariableW(L"GTK_PATH", NULL);
    SetEnvironmentVariableW(L"GIO_EXTRA_MODULES", NULL);

    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    PyStatus status = PyConfig_SetString(&config, &config.home, root);
    if (PyStatus_Exception(status))
        return fail(status);
    status = PyConfig_SetString(&config, &config.run_module, L"librefirma");
    if (PyStatus_Exception(status))
        return fail(status);
    config.parse_argv = 0;
    config.write_bytecode = 0; /* the install folder is precompiled */
    status = PyConfig_SetArgv(&config, __argc, __wargv);
    if (PyStatus_Exception(status))
        return fail(status);

    status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status))
        return fail(status);
    return Py_RunMain();
}
