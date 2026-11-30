param(
    [string]$AssemblyPath = "D:\Documents\REA\clickBye8K-final.exe",
    [string]$OutPath = "D:\Documents\REA\analysis\clickBye8K\il.txt"
)

$ErrorActionPreference = 'Stop'

$src = @"
using System;
using System.Reflection;
using System.Reflection.Emit;
using System.Collections.Generic;
using System.Text;

public static class ILDump
{
    static Dictionary<int, OpCode> ops = new Dictionary<int, OpCode>();
    static ILDump()
    {
        foreach (var f in typeof(OpCodes).GetFields(BindingFlags.Public | BindingFlags.Static))
        {
            var op = (OpCode)f.GetValue(null);
            ops[op.Value & 0xFFFF] = op;
        }
    }

    static string Tok(Module m, Type[] gt, Type[] mt, int tok)
    {
        try
        {
            int table = tok >> 24;
            if (table == 0x0A) return "\"" + m.ResolveString(tok) + "\"";
            if (table == 0x11) return "sig:0x" + tok.ToString("X8");
            MemberInfo mi = m.ResolveMember(tok, gt, mt);
            if (mi is Type t) return t.FullName ?? t.Name;
            if (mi is MethodBase mb) return (mb.DeclaringType != null ? mb.DeclaringType.Name + "::" : "") + mb.Name;
            if (mi is FieldInfo fi) return (fi.DeclaringType != null ? fi.DeclaringType.Name + "::" : "") + fi.Name;
        }
        catch (Exception e) { return "0x" + tok.ToString("X8") + " (" + e.GetType().Name + ")"; }
        return "0x" + tok.ToString("X8");
    }

    public static void DumpType(Type t, StringBuilder sb)
    {
        sb.AppendLine("### TYPE " + t.FullName + (t.IsNested ? " (nested)" : ""));
        var flags = BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static | BindingFlags.Instance | BindingFlags.DeclaredOnly;
        MethodBase[] methods = t.GetMethods(flags);
        foreach (MethodBase mb in methods)
        {
            MethodBody body = null;
            try { body = mb.GetMethodBody(); } catch { }
            sb.AppendLine("");
            sb.AppendLine("== " + mb.DeclaringType.FullName + "::" + mb.Name + " " + mb);
            if (body == null) { sb.AppendLine("   (no body)"); continue; }
            byte[] il = body.GetILAsByteArray();
            if (il == null) { sb.AppendLine("   (no IL)"); continue; }
            Type[] gt = t.IsGenericType ? t.GetGenericArguments() : null;
            Type[] mt = mb.IsGenericMethod ? mb.GetGenericArguments() : null;
            int pos = 0;
            while (pos < il.Length)
            {
                int start = pos;
                int code = il[pos++];
                if (code == 0xFE) code = 0xFE00 | il[pos++];
                OpCode op;
                if (!ops.TryGetValue(code, out op)) { sb.AppendLine(String.Format("  IL_{0:X4}: <unknown {1:X4}>", start, code)); break; }
                string operand = "";
                switch (op.OperandType)
                {
                    case OperandType.InlineNone: break;
                    case OperandType.ShortInlineI:
                        operand = (op == OpCodes.Ldc_I4_S) ? ((sbyte)il[pos]).ToString() : il[pos].ToString();
                        pos += 1; break;
                    case OperandType.InlineI: operand = BitConverter.ToInt32(il, pos).ToString(); pos += 4; break;
                    case OperandType.InlineI8: operand = BitConverter.ToInt64(il, pos).ToString(); pos += 8; break;
                    case OperandType.ShortInlineR: operand = BitConverter.ToSingle(il, pos).ToString(); pos += 4; break;
                    case OperandType.InlineR: operand = BitConverter.ToDouble(il, pos).ToString(); pos += 8; break;
                    case OperandType.ShortInlineVar: operand = "V_" + il[pos].ToString(); pos += 1; break;
                    case OperandType.InlineVar: operand = "V_" + BitConverter.ToUInt16(il, pos).ToString(); pos += 2; break;
                    case OperandType.ShortInlineBrTarget:
                        { sbyte d = (sbyte)il[pos]; pos += 1; operand = "IL_" + (pos + d).ToString("X4"); break; }
                    case OperandType.InlineBrTarget:
                        { int d = BitConverter.ToInt32(il, pos); pos += 4; operand = "IL_" + (pos + d).ToString("X4"); break; }
                    case OperandType.InlineSwitch:
                        {
                            int n = BitConverter.ToInt32(il, pos); pos += 4;
                            var parts = new List<string>();
                            int baseOff = pos + n * 4;
                            for (int i = 0; i < n; i++) { int d = BitConverter.ToInt32(il, pos); pos += 4; parts.Add("IL_" + (baseOff + d).ToString("X4")); }
                            operand = String.Join(", ", parts.ToArray()); break;
                        }
                    case OperandType.InlineString:
                    case OperandType.InlineMethod:
                    case OperandType.InlineField:
                    case OperandType.InlineType:
                    case OperandType.InlineTok:
                    case OperandType.InlineSig:
                        { int tok = BitConverter.ToInt32(il, pos); pos += 4; operand = Tok(mb.Module, gt, mt, tok); break; }
                    default: operand = "?"; break;
                }
                sb.AppendLine(String.Format("  IL_{0:X4}: {1,-12} {2}", start, op.Name, operand));
            }
        }
        foreach (Type nested in t.GetNestedTypes(BindingFlags.Public | BindingFlags.NonPublic)) DumpType(nested, sb);
    }
}
"@

Add-Type -TypeDefinition $src -Language CSharp

$asm = [Reflection.Assembly]::LoadFile($AssemblyPath)
$sb = New-Object System.Text.StringBuilder
foreach ($t in $asm.GetTypes()) {
    try { [ILDump]::DumpType($t, $sb) } catch { $sb.AppendLine("!! failed: " + $t.FullName + " : " + $_.Exception.Message) }
}
[System.IO.File]::WriteAllText($OutPath, $sb.ToString(), (New-Object System.Text.UTF8Encoding($false)))
Write-Output ("written " + $OutPath + " (" + $sb.Length + " chars)")
