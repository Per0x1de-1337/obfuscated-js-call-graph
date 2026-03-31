## WIP

(just another very random project)

This is my attempt to create a call graph for obfuscated js using cdp.


i know this is not at all optimised.
so my approachh is to set breakpoint at most of the lines using the api given from debugger domain (Debugger.getPossibleBreakpoints) and reloading the website and  recording the call-stack-trace for each 
breakpoint and gradually resuming and deleting the breakpoint and thus at the end getting call trace for all bp and thus we can create call-graph for it.


Usecase:
idk

