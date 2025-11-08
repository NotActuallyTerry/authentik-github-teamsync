import os

import authentik_client
import github3
from github3 import GitHub

DRY_RUN = os.environ.get("DRY_RUN", False) == "True"

if DRY_RUN:
    print("Dry run enabled, no changes will be made on GitHub")

# Authentik config
AK_SERVER_URL = os.environ.get("AK_SERVER_URL", None)
AK_API_KEY = os.environ.get("AK_API_KEY", None)

authentik_config = authentik_client.Configuration(
    host=f"{AK_SERVER_URL}/api/v3",
    access_token=AK_API_KEY
)

# GitHub config
GH_APP_ID = int(os.environ.get("GH_APP_ID", None))
with open(os.environ["GH_APP_KEY"], "rb") as key_file:
    GH_APP_KEY = key_file.read()
GH_ORG = os.environ.get("GH_ORG", None)
IGNORE_USER = os.environ.get("IGNORE_USER", None).split(",")


def github_client(app_id: int, app_key: bytes) -> GitHub.Organization:
    """
    Creates a GitHub client from an app ID & key

    :param app_id: The app id of the GitHub app
    :type app_id: int

    :param app_key: The private key of the GitHub app
    :type app_key: bytes

    :return: An authenticated GitHub client object
    :rtype: GitHub
    """

    # Create the client
    ghclient = github3.GitHub()

    # Tell the client to log in
    ghclient.login_as_app(app_id=app_id, private_key_pem=app_key)

    # Get the installations this app has
    installations = [installation.id for installation in gh.app_installations()]

    if len(installations) < 0:
        raise Exception(f"App {app_id} doesn't have any installations")

    # Log into the installation
    # We'll only deal with the first installation for now :)
    # TODO: not this
    ghclient.login_as_app_installation(private_key_pem=app_key, app_id=app_id, installation_id=installations[0])

    print(f"Logged into GitHub with installation ID {installations[0]}")

    return ghclient


def get_github_team_info(organization: GitHub.Organization) -> tuple[dict, dict, dict]:
    """
    Gets information from the GitHub teams attached to a provided organization
    :param organization: A GitHub organization
    :type organization: GitHub.Organization

    :return: A tuple containing multiple dictionaries, with team membership, id -> username map, and team -> id map
    :rtype: tuple
    """

    # Get all GitHub teams & their members
    team_memberships = {}
    id_username_map = {}
    team_id_map = {}

    for team in organization.teams():
        team_id_map[team.name] = team.id

        members = [member for member in team.members()]
        member_list = []

        for member in members:
            # While we have them, we might as well populate the id <-> username mapping with their details
            if not member.id in id_username_map.keys():
                id_username_map[member.id] = member.login
            member_list.append(member.id)

        team_memberships[team.name] = member_list

    return team_memberships, id_username_map, team_id_map


def get_authentik_group_memberships(ak_core: authentik_client.CoreApi, ak_github_user_map: dict, github_team_memberships: dict) -> dict:
    """
    Retrieve the memberships of Authentik groups corresponding to GitHub teams
    :param ak_core: An Authentik Core API client instance
    :type ak_core: authentik_client.CoreApi

    :param ak_github_user_map: A mapping of Authentik user PK (ID) to GitHub user ID

    :param github_team_memberships: A dictionary containing GitHub team memberships
    :type github_team_memberships: dict

    :return: A dictionary containing memberships of Authentik groups
    :rtype: dict
    """

    group_memberships = {}

    for team_name in github_team_memberships.keys():
        authentik_group = ak_core.core_groups_list(name=team_name, page_size=1000).results
        group_members = []

        if len(authentik_group) > 1:
            raise Exception(f"Authentik returned multiple groups for GitHub team {team_name}")

        if len(authentik_group) == 0:
            print(f"Authentik returned no groups for GitHub team {team_name}")
            continue

        for user_name in authentik_group[0].users:
            if user_name in ak_github_user_map.keys():
                group_members.append(int(ak_github_user_map[user_name]))

        group_memberships[team] = group_members

    return group_memberships


akclient = authentik_client.ApiClient(authentik_config)
akcore = authentik_client.CoreApi(akclient)
aksources = authentik_client.SourcesApi(akclient)

# Get a mapping of Authentik user ID <-> GitHub user ID
ak_github_connections = aksources.sources_user_connections_oauth_list(
    source__slug="github",
    page_size=1000
)

ak_github_user_map = {connection.pk: connection.identifier for connection in ak_github_connections.results}

gh = github_client(app_id=GH_APP_ID, app_key=GH_APP_KEY)
org = gh.organization(GH_ORG)

team, github_id_username_map, github_team_id_map  = get_github_team_info(org)
groups = get_authentik_group_memberships(ak_core=akcore, github_team_memberships=team, ak_github_user_map=ak_github_user_map)

# Now for the fun stuffs!!!!!!!
for group in groups:
    github_members = set(team[group])
    authentik_members = set(group[group])

    if github_members == authentik_members:
        print(f"{group}: no GitHub membership updates required")
        continue

    print(f"{group}: synchronising..")

    users_to_add =  authentik_members - github_members
    users_to_remove = github_members - authentik_members

    gh_team = org.team(team_id=github_team_id_map[group])

    for user in users_to_add:
        if not user in github_id_username_map.keys():
            try:
                github_id_username_map[user] = gh.user_with_id(user)
            except Exception as e:
                raise Exception(f"Could not find user ID {user} on GitHub: {e}")

        try:
            if not DRY_RUN:
                gh_team.add_or_update_membership(github_id_username_map[user])
            print(f"{group}: adding {github_id_username_map[user]}")
        except Exception as e:
            raise Exception(f"Could not add user {user} to {group} on GitHub: {e}")

    for user in users_to_remove:
        if not user in github_id_username_map.keys():
            try:
                github_id_username_map[user] = gh.user_with_id(user)
            except Exception as e:
                raise Exception(f"Could not find user ID {user} on GitHub???? Kinda weird, considering GitHub gave us this ID but whatever: {e}")
        try:
            if not DRY_RUN:
                gh_team.remove_membership(github_id_username_map[user])
            print(f"{group}: removing {github_id_username_map[user]}")
        except Exception as e:
            raise Exception(f"Could not remove user {user} from {group} on GitHub: {e}")

    print(f"{group}: finished synchronising")