"""SG at Hermes' optional backend-bound file policy hook (P2)."""
from ..safety import fail_closed
from . import tool_gate
from .reviewer import gate, runtime, schedule


@fail_closed
def before_tool(*, tool_name, args, **ids):
    if tool_name in gate.FILE_TOOLS:
        return None
    return tool_gate.pre_tool_call(tool_name=tool_name, args=args, **ids)


@fail_closed
def reviewer_before_tool(*, tool_name, args, **ids):
    if tool_name in gate.FILE_TOOLS:
        return None
    return runtime.pre_tool_call(tool_name=tool_name, args=args, **ids)


@fail_closed
def pre_file_write(*, tool_name, args, targets, namespace, **ids):
    if namespace != "host":
        raise ValueError("Unsupported file policy namespace")
    findings = gate.findings_for_resolved_tool(tool_name, args, targets)
    folder = tool_gate.folder_of(args, ids)
    findings += tuple(finding for finding in schedule.check(tool_name, args, folder)[0] if finding not in findings)
    directive = tool_gate.directive_for_findings(tool_name, findings, tool_gate.where(tool_name, args, folder) if findings else ())
    if directive is not None:
        return directive
    return runtime.pre_tool_call(
        tool_name=tool_name, args={**args, "resolved_targets": targets}, hard_checked=True, **ids)
