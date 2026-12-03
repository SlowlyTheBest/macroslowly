; Inno Setup 6.7+ installer for SlowlyMacroV1.
; Build: ISCC.exe installer.iss
; Requires dist\macro_app.exe and the files in assets\.

#define MyAppName "SlowlyMacroV1"
#define MyAppVersion "1.0.2"
#define MyAppPublisher "SlowlyTheBest"
#define MyAppExeName "macro_app.exe"
#define MyAppId "{{B7E3B5A1-7D2A-4A7B-9C0E-5A9F3D6C2E11}"

[Setup]
AppId={#MyAppId}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL=https://github.com/SlowlyTheBest/macroslowly
AppSupportURL=https://github.com/SlowlyTheBest/macroslowly
AppUpdatesURL=https://github.com/SlowlyTheBest/macroslowly/releases
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=dist
OutputBaseFilename=SlowlyMacroV1-Setup
SetupIconFile=assets\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern dark windows11 includetitlebar hidebevels
WizardBackColor=#0A0A0C
WizardBackColorDynamicDark=#0A0A0C
WizardBackImageFile=assets\wizard-back.png
WizardBackImageOpacity=255
WizardImageFile=assets\wizard-large.bmp
WizardSmallImageFile=assets\wizard-small.bmp
WizardImageStretch=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
CloseApplications=yes
RestartApplications=no
UsePreviousAppDir=yes
VersionInfoVersion=1.0.2.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} Installer
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}

[Languages]
Name: "ukrainian"; MessagesFile: "compiler:Languages\Ukrainian.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce

[Files]
Source: "dist\macro_app.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "assets\splash.bmp"; Flags: dontcopy

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall; Check: not IsSkipLaunch

[UninstallDelete]
Type: dirifempty; Name: "{app}"

[Code]
function IsSkipLaunch: Boolean;
begin
  Result := Pos('/SKIPLAUNCH', Uppercase(GetCmdTail)) > 0;
end;

procedure ShowSplash;
var
  SplashForm: TSetupForm;
  SplashImage: TBitmapImage;
begin
  SplashForm := CreateCustomForm(600, 360, True, True);
  try
    SplashForm.BorderStyle := bsNone;
    SplashForm.Color := $0C0A0A;
    SplashForm.Position := poScreenCenter;
    SplashForm.FormStyle := fsStayOnTop;

    SplashImage := TBitmapImage.Create(SplashForm);
    SplashImage.Parent := SplashForm;
    SplashImage.SetBounds(0, 0, 600, 360);
    ExtractTemporaryFile('splash.bmp');
    SplashImage.Bitmap.LoadFromFile(ExpandConstant('{tmp}\splash.bmp'));

    SplashForm.Show;
    SplashForm.BringToFront;
    SplashForm.Update;
    Sleep(2500);
  finally
    SplashForm.Free;
  end;
end;

procedure InitializeWizard;
begin
  if not WizardSilent then
  begin
    WizardForm.Hide;
    ShowSplash;
    WizardForm.Show;
  end;
end;
