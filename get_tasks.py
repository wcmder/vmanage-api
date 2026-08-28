

from sdwan_api import authenticate, get_tasks
from conf import DEFAULT_PROJECT, PROJECT_CONFIG
import argparse

def main():
    parser = argparse.ArgumentParser(description="Fetch Task from vManage")
    parser.add_argument("-p", "--project", default=DEFAULT_PROJECT, help="Project name (default: %(default)s)")
    args = parser.parse_args()

    project = args.project.strip().lower()
    if project not in PROJECT_CONFIG:
        print(f"[ERROR] Unknown project '{project}'. Valid options: {', '.join(PROJECT_CONFIG.keys())}")
        return

    config = PROJECT_CONFIG[project]
    print(f"Using project: {project}")    
        
    try:
        session, data = authenticate(config)
        tasks = get_tasks(session, config["vmanage_host"])
        
        print(f"\n✅ Retrieved {len(tasks)} tasks\n")
        for task in tasks:
            print(f"  Name: {task.get('name')}")
            print(f"  Action: {task.get('action')}")
            print(f"  userSessionUserName: {task.get('userSessionUserName')}")
            print(f"  Status: {task.get('status')}")
            print(f"  ProcessId: {task.get('processId')}")
            print("-" * 40)
    except Exception as e:
        print(f"❌ Error: {e}")

if __name__ == "__main__":
    main()
