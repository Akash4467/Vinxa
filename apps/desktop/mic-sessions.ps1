# Prints, every few seconds, one JSON line listing the processes recording from any microphone:
# the active capture sessions Windows itself uses for its taskbar microphone icon (WASAPI).
# Runs until the process `-ParentId` (the desktop app) has exited.
param([Parameter(Mandatory)][int]$ParentId, [int]$IntervalSeconds = 3)
$ErrorActionPreference = "Stop"

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")] class MMDeviceEnumerator {}

[ComImport, Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceEnumerator {
    [PreserveSig] int EnumAudioEndpoints(int dataFlow, int stateMask, out IMMDeviceCollection devices);
}

[ComImport, Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDeviceCollection {
    [PreserveSig] int GetCount(out int count);
    [PreserveSig] int Item(int index, out IMMDevice device);
}

[ComImport, Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IMMDevice {
    [PreserveSig] int Activate(ref Guid iid, int context, IntPtr parameters, [MarshalAs(UnmanagedType.IUnknown)] out object result);
}

[ComImport, Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionManager2 {
    [PreserveSig] int GetAudioSessionControl(IntPtr a, int b, IntPtr c);
    [PreserveSig] int GetSimpleAudioVolume(IntPtr a, int b, IntPtr c);
    [PreserveSig] int GetSessionEnumerator(out IAudioSessionEnumerator sessions);
}

[ComImport, Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionEnumerator {
    [PreserveSig] int GetCount(out int count);
    [PreserveSig] int GetSession(int index, out IAudioSessionControl2 session);
}

// IAudioSessionControl's nine methods come first; only GetState and GetProcessId are used.
[ComImport, Guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAudioSessionControl2 {
    [PreserveSig] int GetState(out int state);
    [PreserveSig] int GetDisplayName(IntPtr a);
    [PreserveSig] int SetDisplayName(IntPtr a, IntPtr b);
    [PreserveSig] int GetIconPath(IntPtr a);
    [PreserveSig] int SetIconPath(IntPtr a, IntPtr b);
    [PreserveSig] int GetGroupingParam(IntPtr a);
    [PreserveSig] int SetGroupingParam(IntPtr a, IntPtr b);
    [PreserveSig] int RegisterAudioSessionNotification(IntPtr a);
    [PreserveSig] int UnregisterAudioSessionNotification(IntPtr a);
    [PreserveSig] int GetSessionIdentifier(IntPtr a);
    [PreserveSig] int GetSessionInstanceIdentifier(IntPtr a);
    [PreserveSig] int GetProcessId(out int processId);
}

public static class Microphones {
    const int Capture = 1, Active = 1, SessionActive = 1, AllContexts = 23;

    public static int[] RecordingProcesses() {
        var ids = new HashSet<int>();
        var enumerator = (IMMDeviceEnumerator)new MMDeviceEnumerator();
        IMMDeviceCollection devices;
        if (enumerator.EnumAudioEndpoints(Capture, Active, out devices) != 0) return new int[0];
        int deviceCount;
        devices.GetCount(out deviceCount);
        var managerId = typeof(IAudioSessionManager2).GUID;
        for (int d = 0; d < deviceCount; d++) {
            IMMDevice device;
            object manager;
            IAudioSessionEnumerator sessions;
            int sessionCount;
            if (devices.Item(d, out device) != 0) continue;
            if (device.Activate(ref managerId, AllContexts, IntPtr.Zero, out manager) != 0) continue;
            if (((IAudioSessionManager2)manager).GetSessionEnumerator(out sessions) != 0) continue;
            sessions.GetCount(out sessionCount);
            for (int s = 0; s < sessionCount; s++) {
                IAudioSessionControl2 session;
                int state, processId;
                if (sessions.GetSession(s, out session) != 0) continue;
                if (session.GetState(out state) == 0 && state == SessionActive && session.GetProcessId(out processId) == 0 && processId != 0) ids.Add(processId);
            }
        }
        var result = new int[ids.Count];
        ids.CopyTo(result);
        return result;
    }
}
"@

while (Get-Process -Id $ParentId -ErrorAction SilentlyContinue) {
    $processes = foreach ($id in [Microphones]::RecordingProcesses()) {
        $process = Get-Process -Id $id -ErrorAction SilentlyContinue
        if ($process) { [pscustomobject]@{ pid = $id; name = $process.ProcessName + ".exe"; path = $process.Path } }
    }
    [Console]::Out.WriteLine((ConvertTo-Json -Compress -InputObject @($processes)))
    [Console]::Out.Flush()
    Start-Sleep -Seconds $IntervalSeconds
}
