; Instalador de FloppyBank para Windows XP SP3, 7, 8, 10 y 11 (32 y 64 bits).
#define Version "0.2.0"

[Setup]
AppName=FloppyBank
AppVersion={#Version}
AppPublisher=FloppyBank
DefaultDirName={pf}\FloppyBank
DefaultGroupName=FloppyBank
OutputBaseFilename=FloppyBank-{#Version}-Windows-XP-10-11-Setup
OutputDir=..\dist
Compression=lzma2/ultra
SolidCompression=yes
MinVersion=5.1sp3
PrivilegesRequired=admin
SetupIconFile=..\src\fbsimple\assets\logo.ico
UninstallDisplayIcon={app}\fbsimple\assets\logo.ico
DisableProgramGroupPage=yes
WizardImageStretch=no

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "desktopicon"; Description: "Crear un acceso directo en el escritorio"; GroupDescription: "Accesos directos:"

[Files]
Source: "..\build\win\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion createallsubdirs

[Icons]
Name: "{group}\FloppyBank"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\FloppyBank.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\fbsimple\assets\logo.ico"
Name: "{group}\Desinstalar FloppyBank"; Filename: "{uninstallexe}"
Name: "{commondesktop}\FloppyBank"; Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\FloppyBank.pyw"""; WorkingDir: "{app}"; IconFilename: "{app}\fbsimple\assets\logo.ico"; Tasks: desktopicon

[Run]
Filename: "{app}\python\pythonw.exe"; Parameters: """{app}\FloppyBank.pyw"""; WorkingDir: "{app}"; Description: "Abrir FloppyBank"; Flags: postinstall nowait skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}\fbsimple\__pycache__"
Type: filesandordirs; Name: "{app}\python"
