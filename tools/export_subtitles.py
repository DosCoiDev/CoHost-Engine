"""Regenerate SRT from the playback timing journal without any external API."""
from pathlib import Path
import argparse
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from subtitles import export_srt

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('journal',type=Path)
    parser.add_argument('--output',required=True,type=Path,help='New SRT file; never overwrite existing files')
    parser.add_argument('--offset',type=float,help='Override recorded offset, positive shifts later')
    args=parser.parse_args()
    try:
        count=export_srt(args.journal,args.output,offset_seconds=args.offset)
    except (ValueError,OSError) as error:
        parser.error(str(error))
    print(f'{count} cues -> {args.output}')

if __name__=='__main__':main()
