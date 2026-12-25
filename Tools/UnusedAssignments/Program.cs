using System;
using System.Collections.Generic;
using System.Collections.Immutable;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using System.Threading.Tasks;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;
using Microsoft.CodeAnalysis.Diagnostics;

internal static class Program
{
    private const string Rule = "IDE0059";

    private sealed record SourceChange(string Path, string Before, string After);
    private sealed record Finding(string Key, int Line, string Message);

    private static readonly string[][] _unitySymbols =
    {
        new[] { "UNITY_6000_0_OR_NEWER", "UNITY_EDITOR", "UNITY_EDITOR_LINUX", "UNITY_ANDROID" },
        new[] { "UNITY_6000_0_OR_NEWER", "UNITY_ANDROID" },
        new[] { "UNITY_6000_0_OR_NEWER", "UNITY_IOS" },
        new[] { "UNITY_6000_0_OR_NEWER", "UNITY_WEBGL" }
    };

    private static async Task<int> Main(string[] args)
    {
        var analyzerType = Assembly.Load("Microsoft.CodeAnalysis.CSharp.CodeStyle").GetType(
            "Microsoft.CodeAnalysis.CSharp.RemoveUnusedParametersAndValues.CSharpRemoveUnusedParametersAndValuesDiagnosticAnalyzer",
            throwOnError: true);
        var analyzer = (DiagnosticAnalyzer)Activator.CreateInstance(analyzerType, nonPublic: true);
        if (!analyzer.SupportedDiagnostics.Any(descriptor => descriptor.Id == Rule))
            throw new InvalidOperationException($"The SDK analyzer does not support {Rule}.");

        var references = Directory.GetFiles(Path.GetDirectoryName(typeof(object).Assembly.Location), "*.dll")
            .Select(path => MetadataReference.CreateFromFile(path)).ToImmutableArray<MetadataReference>();
        var options = new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary)
            .WithSpecificDiagnosticOptions(ImmutableDictionary<string, ReportDiagnostic>.Empty.Add(Rule, ReportDiagnostic.Warn));

        var changes = JsonSerializer.Deserialize<SourceChange[]>(File.ReadAllText(args.Single()));
        var rejected = 0;
        var retained = 0;
        foreach (var change in changes)
        {
            var baseline = (await Analyze(change.Path, change.Before, analyzer, references, options))
                .GroupBy(finding => finding.Key).ToDictionary(group => group.Key, group => group.Count());
            foreach (var finding in await Analyze(change.Path, change.After, analyzer, references, options))
            {
                if (baseline.TryGetValue(finding.Key, out var remaining) && remaining > 0)
                {
                    baseline[finding.Key] = remaining - 1;
                    retained++;
                    continue;
                }

                Console.WriteLine($"{change.Path}:{finding.Line}: {Rule}: {finding.Message}");
                rejected++;
            }
        }

        Console.WriteLine($"{Rule}: {rejected} new, {retained} existing across {changes.Length} changed C# files.");
        return rejected == 0 ? 0 : 1;
    }

    private static async Task<IEnumerable<Finding>> Analyze(
        string path, string source, DiagnosticAnalyzer analyzer, ImmutableArray<MetadataReference> references,
        CSharpCompilationOptions options)
    {
        var findings = new Dictionary<int, Finding>();
        if (source == null)
            return findings.Values;

        var seen = new HashSet<string>();
        foreach (var symbols in _unitySymbols)
        {
            var parseOptions = new CSharpParseOptions(LanguageVersion.CSharp9, preprocessorSymbols: symbols);
            var tree = CSharpSyntaxTree.ParseText(source, parseOptions, path);
            var root = await tree.GetRootAsync();
            var activeText = string.Join("\n", root.DescendantTokens().Select(token => token.SpanStart + ":" + token.Text));
            if (!seen.Add(activeText))
                continue;

            var compilation = CSharpCompilation.Create("AssignmentCheck", new[] { tree }, references, options);
            var diagnostics = await compilation.WithAnalyzers(ImmutableArray.Create(analyzer)).GetAnalyzerDiagnosticsAsync();
            foreach (var diagnostic in diagnostics)
            {
                if (diagnostic.Id == "AD0001")
                    throw new InvalidOperationException(diagnostic.ToString());

                if (diagnostic.Id != Rule || !diagnostic.Location.IsInSource)
                    continue;

                var span = diagnostic.Location.SourceSpan;
                var node = root.FindNode(span, getInnermostNodeForTie: true);
                var assignment = node.AncestorsAndSelf().FirstOrDefault(candidate =>
                    candidate is VariableDeclaratorSyntax or AssignmentExpressionSyntax or ArgumentSyntax or StatementSyntax) ?? node;
                var scope = node.Ancestors().Reverse().Select(DeclarationName).Where(name => name != null);
                var key = string.Join("/", scope) + "|" + TokenText(assignment);
                var line = tree.GetLineSpan(span).StartLinePosition.Line + 1;
                findings.TryAdd(span.Start, new Finding(key, line, diagnostic.GetMessage()));
            }
        }

        return findings.OrderBy(pair => pair.Key).Select(pair => pair.Value);
    }

    private static string DeclarationName(SyntaxNode node) => node switch
    {
        BaseNamespaceDeclarationSyntax declaration => TokenText(declaration.Name),
        TypeDeclarationSyntax type => $"{type.Identifier.ValueText}#{type.Arity}",
        MethodDeclarationSyntax method =>
            TokenText(method.ExplicitInterfaceSpecifier) + $"{method.Identifier.ValueText}#{method.Arity}{ParameterTypes(method.ParameterList)}",
        ConstructorDeclarationSyntax constructor => constructor.Identifier.ValueText + ParameterTypes(constructor.ParameterList),
        LocalFunctionStatementSyntax function => function.Identifier.ValueText + ParameterTypes(function.ParameterList),
        OperatorDeclarationSyntax op => $"operator {op.OperatorToken.Text}{ParameterTypes(op.ParameterList)}",
        ConversionOperatorDeclarationSyntax conversion =>
            $"operator {TokenText(conversion.Type)}{ParameterTypes(conversion.ParameterList)}",
        IndexerDeclarationSyntax indexer =>
            TokenText(indexer.ExplicitInterfaceSpecifier) + "this" + ParameterTypes(indexer.ParameterList),
        PropertyDeclarationSyntax property => TokenText(property.ExplicitInterfaceSpecifier) + property.Identifier.ValueText,
        EventDeclarationSyntax eventMember => TokenText(eventMember.ExplicitInterfaceSpecifier) + eventMember.Identifier.ValueText,
        AccessorDeclarationSyntax accessor => accessor.Keyword.ValueText,
        _ => null
    };

    private static string ParameterTypes(BaseParameterListSyntax parameters) =>
        "(" + string.Join(",", parameters.Parameters.Select(ParameterSignature)) + ")";

    private static string ParameterSignature(ParameterSyntax parameter)
    {
        var modifiers = string.Join(" ", parameter.Modifiers.Select(modifier => modifier.Text));
        return modifiers + ":" + TokenText(parameter.Type);
    }

    private static string TokenText(SyntaxNode node) =>
        node == null ? "" : string.Join(" ", node.DescendantTokens().Select(token => token.Text));
}
