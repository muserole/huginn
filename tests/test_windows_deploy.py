"""Inspect Windows task definitions offline. Never register tasks or request credentials."""
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import unittest


WINDOWS = Path(__file__).resolve().parents[1] / 'deploy' / 'windows'
# Windows PowerShell 5.1 can interpret BOM-less UTF-8 as the system codepage.
INSTALL = (WINDOWS / 'Install-Huginn.ps1').read_text(encoding='ascii')
REMOVE = (WINDOWS / 'Remove-Huginn.ps1').read_text(encoding='ascii')
POWERSHELL = shutil.which('powershell.exe') or shutil.which('pwsh')


class WindowsDeployTests(unittest.TestCase):
    def test_actions_share_paths_and_quote_chinese_directory_names(self):
        app, data, dest = r'C:\研究 软件', r'D:\采集 数据', r'E:\每日 备份'
        variables = {'$manage': app + r'\manage.py', '$backup': app + r'\backup.py',
                     '$config': data + r'\sources.json', '$outputDir': data + r'\out', '$BackupDir': dest,
                     '$ai': app + r'\ai.py', '$database': data + r'\out\monitor\state.sqlite3',
                     '$McpPublicUrl': 'https://research.example.org/mcp'}
        for variable, directory, filename in [('python', 'app', r'.venv\Scripts\python.exe'),
                                              ('ai', 'app', 'ai.py'), ('manage', 'app', 'manage.py'), ('backup', 'app', 'backup.py'),
                                              ('config', 'DataDir', 'sources.json'), ('outputDir', 'DataDir', 'out')]:
            self.assertIn("$%s = Join-Path $%s '%s'" % (variable, directory, filename), INSTALL)
        self.assertIn('$action.Path = $python', INSTALL)
        self.assertIn('$action.WorkingDirectory = $app', INSTALL)
        self.assertIn('$action.Arguments = $Arguments', INSTALL)
        inputs = ['--config', variables['$config'], '--out', variables['$outputDir']]
        for task, expected in [('main', [variables['$manage'], '--service', *inputs]),
                               ('mcp', [variables['$ai'], 'http', '--database', variables['$database'],
                                        '--public-url', variables['$McpPublicUrl'], '--port', '8766']),
                               ('copy', [variables['$backup'], 'create', *inputs, '--dest', dest, '--keep', '14'])]:
            with self.subTest(task=task):
                template, params = re.search(r"^\s*\$%sArgs = '([^']+)' -f (.+)$" % task, INSTALL, re.M).groups()
                command = template.format(*(variables[key] for key in params.split(', ')))
                parts = [word.strip('"') for word in shlex.split(command, posix=False)]
                self.assertEqual(parts, ['-B', '-X', 'utf8', *expected])

    def test_optional_mcp_only_uses_existing_files_and_exact_https_endpoint(self):
        self.assertIn("if ($Initialize) { throw 'Register MCP separately", INSTALL)
        self.assertIn("$names = @('Huginn-MCP')", INSTALL)
        self.assertIn(r"$database = Join-Path $outputDir 'monitor\state.sqlite3'", INSTALL)
        self.assertIn('$required = @($python, $ai, $database, "$database.mcp-keys.sqlite3")', INSTALL)
        self.assertIn("$boot.Delay = if ($McpPublicUrl) { 'PT1M' }", INSTALL)
        self.assertIn('if (-not $McpPublicUrl -and -not (Test-Path -LiteralPath $BackupDir', INSTALL)
        self.assertIn("if ($McpOnly) { $names = @('Huginn-MCP') }", REMOVE)
        self.assertNotIn('HUGINN_MCP_TOKEN', INSTALL)
        pattern = re.search(r"\$McpPublicUrl -cnotmatch '([^']+)'", INSTALL).group(1)
        # The .NET strict end anchor is spelled \Z on Python 3.11.
        allowed = re.compile(pattern.replace(r'\z', r'\Z'))
        self.assertRegex('https://reports-12.example.org/mcp', allowed)
        for addr in ('http://example.org/mcp', 'https://user@example.org/mcp', 'https://127.0.0.1/mcp',
                     'https://example.org/mcp?secret=x', 'https://example.org/mcp#fragment',
                     'https://example.org/MCP', 'https://a..org/mcp', 'https://example.org/mcp\n',
                     'https://example.org/mcp" --port 9999', 'https://example.org:8765/mcp'):
            self.assertNotRegex(addr, allowed)

    def test_background_account_and_task_lifetimes(self):
        for script in (INSTALL, REMOVE):
            self.assertIn('#Requires -Version 5.1', script)
            self.assertIn('#Requires -RunAsAdministrator', script)
        for check in ('Get-LocalUser -Name $UserName', "Get-LocalGroupMember -SID 'S-1-5-32-544'",
                      '.Principal.LogonType = 1', '.Principal.RunLevel = 0', '-AsSecureString',
                      '.Settings.MultipleInstances = 2', '.Settings.StartWhenAvailable = $true',
                      '$main.Triggers.Create(8)', "ExecutionTimeLimit = 'PT0S'", "RestartInterval = 'PT1M'",
                      'RestartCount = 5', '$copy.Triggers.Create(2)', '$daily.DaysInterval = 1',
                      '::Today.AddMinutes(150)', '$daily.StartBoundary ='):
            self.assertIn(check, INSTALL)
        self.assertNotIn('-AsPlainText', INSTALL)
        self.assertNotIn('--ask-mail', INSTALL)
        self.assertEqual(INSTALL.count('.Password'), 1)

    def test_no_overwrite_or_file_removal(self):
        self.assertIn("if ($Initialize -and ((Test-Path -LiteralPath $DataDir)", INSTALL)
        self.assertIn('[IO.File]::Copy($template, $config, $false)', INSTALL)
        self.assertIn('$acl.SetAccessRuleProtection($true, $false)', INSTALL)
        self.assertIn('RegisterTaskDefinition($names[$i], $definitions[$i], 2,', INSTALL)
        self.assertIn('$root.DeleteTask($task.Name, 0)', INSTALL)
        self.assertIn('Huginn Python v1 / ', INSTALL)
        self.assertIn('Huginn Python v1 / ', REMOVE)
        self.assertIn("$names = @('Huginn', 'Huginn-Backup')", REMOVE)
        self.assertIn("$task.Name -notin $names", REMOVE)
        self.assertLess(REMOVE.index('$task.GetInstances(0)'), REMOVE.index('DeleteTask'))
        self.assertNotRegex(REMOVE, r'(?i)Remove-Item|Remove-LocalUser|::Delete\(')

    @unittest.skipUnless(POWERSHELL, '需要 PowerShell 解析器')
    def test_powershell_parses_without_execution(self):
        code = """
        foreach ($file in Get-ChildItem -Filter '*.ps1') {
            $errors = $null
            [void][System.Management.Automation.Language.Parser]::ParseFile(
                $file.FullName, [ref]$null, [ref]$errors)
            if ($errors) { $errors; exit 1 }
        }
        """
        subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', code],
                       cwd=WINDOWS, check=True, timeout=15)
