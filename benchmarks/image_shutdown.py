#!/usr/bin/env python3
"""Finite owned-curses exit checks without post-main joins or private media."""
import argparse
import json
from pathlib import Path
import statistics
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_image_shutdown import InterpreterImageExitTests


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--samples',type=int,default=3)
    parser.add_argument('--output',type=Path,required=True)
    args = parser.parse_args()
    if not 1 <= args.samples <= 5:
        parser.error('use 1-5 samples')
    test = InterpreterImageExitTests()
    observations=[]
    for failure in (False,True):
        for hold in (0,.075):
            rows=[test.exercise(failure=failure,cleanup_hold=hold) for _ in range(args.samples)]
            values=[row['quit_or_error_to_process_exit_ms'] for row in rows]
            observations.append({'trigger':'caught UI error' if failure else 'q',
                                 'cleanup_hold_ms':hold*1000,'samples':rows,
                                 'median_ms':round(statistics.median(values),3),'max_ms':max(values)})
    report={'python':sys.version.split()[0],'observations':observations,
            'scope':'Finite owned-curses/helper cancellation, with optional 75 ms worker cleanup hold. '
                    'No post-main test joins, main-thread cleanup sleeps, user cache, network or private media. '
                    'Times include harness scheduling/polling, not native Ghostty paint or an OS exit deadline.'}
    args.output.write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({**report,'observations':[{key:value for key,value in row.items() if key!='samples'}
                                             for row in observations]},indent=2))


if __name__=='__main__':
    main()
