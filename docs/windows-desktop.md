# Camayoc Memory on Windows: install guide

This page is for someone using Claude Desktop on Windows who wants Claude to
remember decisions between conversations. You will use Windows PowerShell,
which comes with Windows, to check the download. You do not need Python.

**Status:** the Windows extension is built and tested automatically on every
release. Hands-on testing on a fresh Windows PC through Claude Desktop is not
finished yet. Screens may differ slightly from what is described here. If they
do, please report what you saw (see the last section).

## What you need

- Windows 10 or 11, 64-bit, on an Intel or AMD processor. Windows on ARM
  (for example a Snapdragon laptop) has not been tested.
- Claude Desktop, installed and signed in.
- About 200 MB of free disk space.

## Install

**If SmartScreen or your antivirus warns you at any point, stop.** Close
the installer and leave any quarantined files in quarantine. Do not bypass
the warning, restore files or disable protection. Ask your IT team or the
[Camayoc maintainers](https://github.com/intigraph/camayoc/issues) to review
the warning before you continue. Include the release tag, file name and
warning text, with personal details removed.

### Download and check the Windows file

1. Open the [latest Camayoc release](https://github.com/intigraph/camayoc/releases/latest).
   If you already have a download, find its version in
   [all releases](https://github.com/intigraph/camayoc/releases).
   For example, `camayoc-0.1.13-windows-x64.mcpb` goes with tag `v0.1.13`.
2. Under **Assets** on that release, save the file ending in
   `-windows-x64.mcpb` and the checksum receipt `desktop-windows-x64.sha256`
   in the same folder. Leave the bundle unopened.
3. Open the receipt in Notepad. It should contain a 64-character code
   (the SHA-256 checksum) followed by the exact Windows bundle file name.
4. In File Explorer, open the folder containing the download. Click the
   address bar, type `powershell` and press Enter. Run this command,
   replacing the example file name with yours:

   ```powershell
   (Get-FileHash -LiteralPath '.\camayoc-0.1.13-windows-x64.mcpb' -Algorithm SHA256).Hash
   ```

5. Compare all 64 characters with the code in Notepad. Uppercase and
   lowercase letters count as the same.

**Stop and ask IT or the maintainers for help** if the release or receipt
is missing, the name or checksum differs, or you cannot complete the check.
A match only confirms that the file agrees with the receipt. It does not
authenticate the publisher, rule out malware or override a security warning.

### Install the checked bundle

1. If the check passed and there were no warnings, open Claude Desktop
   and double-click the checked `.mcpb` file. If Windows asks which app
   should open it, choose Claude. You can also drag the file onto the
   Claude Desktop window, or use **Settings → Extensions**.
2. Claude Desktop shows an install screen for **Camayoc Memory**. Click
   **Install**, then make sure the extension is switched on.

## First use

Start a new conversation in Claude Desktop and type:

> Record a decision by owner, about owner, on the new topic desktop-trial:
> I chose to keep my decisions in local memory.

Claude asks for permission to use the Camayoc Memory tool the first time.
Allow it. The first start can take up to a minute while the memory store is
set up.

Then fully quit Claude Desktop: right-click its icon near the clock in the
taskbar and choose **Quit**. Closing the window is not enough. Open Claude
Desktop again, start a new conversation and type:

> Recall my decisions on desktop-trial.

Claude should answer with the decision you recorded. If it does, everything
works.

## Where your memory is kept

Your memory lives on your own PC, in `%APPDATA%\Camayoc`. To open the
folder, paste that into the File Explorer address bar. It usually means
`C:\Users\<your name>\AppData\Roaming\Camayoc`. Nothing is sent to a server
by this extension, apart from your conversation with Claude itself.

- Updating or removing the extension keeps your memory.
- To back it up, quit Claude Desktop and copy the `Camayoc` folder.
- Only one Claude Desktop window can use the memory at a time. If Claude says
  the store is already in use, quit every Claude Desktop window and open it again.

## The read-only knowledge connector (optional)

Separately from the extension, you may be given a web address for a
**read-only connector**. It lets Claude answer a fixed list of questions about
a published knowledge pack. It cannot see or change your memory.

1. In Claude Desktop, open **Settings → Connectors**.
2. Click **Add custom connector**. Enter a name, for example
   `Camayoc knowledge`, and paste the web address you were given.
   Leave the advanced settings empty, then click **Add**.
3. In a new conversation, ask: *"List the questions the Camayoc knowledge
   connector can answer"*, then ask one of them.

Adding a custom connector depends on your Claude plan. If you do not see
**Add custom connector**, or it is greyed out, your plan does not allow it,
or on a Team or Enterprise plan an administrator has to add it for you.
Anthropic's current rules are in
[Getting started with custom connectors](https://support.claude.com/en/articles/11175166-getting-started-with-custom-connectors-using-remote-mcp).
The memory extension above works without a connector.

## If something goes wrong

- **The extension shows an error or stays disconnected:** turn it off and on
  under **Settings → Extensions**. If that does not help, quit and reopen
  Claude Desktop.
- **Claude says it has no memory tools:** check that Camayoc Memory is
  switched on under **Settings → Extensions**, and start a new conversation.
- **Still stuck:** open an issue at
  <https://github.com/intigraph/camayoc/issues> or tell the person who sent
  you this guide. Include your Windows version, your Claude Desktop version
  (**Help → About**), the exact error text and any SmartScreen or antivirus
  message. Do not include the contents of your memory folder.
