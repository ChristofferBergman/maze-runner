#!/usr/bin/env python3
"""Generate a grid maze in Neo4j (Cypher 25); install: pip install neo4j.

Example:
  python generate_maze.py --url neo4j+s://HOST --db neo4j --user neo4j \
      --width 20 --height 15 --spacing 10 --loops 0.1 --min-distance 40

Password is prompted for unless --password is supplied. Each run appends a new
maze, identified by a printed mazeId. North is positive Cartesian y.
"""

import argparse
from collections import deque
from getpass import getpass
import math
import random
from uuid import uuid4


# Relationship direction is always measured from its stored source to target.
DIRECTIONS = [(0, 1, "N"), (0, -1, "S"), (1, 0, "E"), (-1, 0, "W")]


def generate(width, height, loops, rng):
    """Return doors, farthest room from (0, 0), and shortest distance to it."""
    neighbors = {(x, y): [] for y in range(height) for x in range(width)}
    visited, active, doors = {(0, 0)}, [(0, 0)], []

    def open_door(a, b, direction):
        doors.append((a, b, direction))
        neighbors[a].append(b)
        neighbors[b].append(a)

    # Growing Tree: mix long corridors (newest) with branches (random).
    while active:
        a = active[-1] if rng.random() < 0.7 else rng.choice(active)
        choices = []
        for dx, dy, direction in DIRECTIONS:
            b = (a[0] + dx, a[1] + dy)
            if b in neighbors and b not in visited:
                choices.append((b, direction))
        if not choices:
            active.remove(a)
            continue
        b, direction = rng.choice(choices)
        open_door(a, b, direction)
        visited.add(b)
        active.append(b)

    # List each remaining wall once: only look north and east.
    walls = []
    for a in neighbors:
        for dx, dy, direction in [(0, 1, "N"), (1, 0, "E")]:
            b = (a[0] + dx, a[1] + dy)
            if b in neighbors and b not in neighbors[a]:
                walls.append((a, b, direction))
    count = min(len(walls), max(1, round(loops * len(walls)))) if loops else 0
    for a, b, direction in rng.sample(walls, count):
        open_door(a, b, direction)

    # Measure shortest routes AFTER loops have introduced possible shortcuts.
    distances, queue = {(0, 0): 0}, deque([(0, 0)])
    while queue:
        a = queue.popleft()
        for b in neighbors[a]:
            if b not in distances:
                distances[b] = distances[a] + 1
                queue.append(b)
    end = max(distances, key=distances.get)
    return doors, end, distances[end]


def save(tx, maze_id, rooms, doors, end_id):
    """Import one maze atomically; no database work happens during generation."""
    tx.run("""CYPHER 25
        UNWIND $rooms AS row
        CREATE (r:Room {mazeId: $mazeId, id: row.id,
                       position: point({x: row.x, y: row.y, crs: 'cartesian'})})
        FOREACH (_ IN CASE WHEN row.id = 0 THEN [1] ELSE [] END |
            SET r:Start)
        FOREACH (_ IN CASE WHEN row.id = $endId THEN [1] ELSE [] END |
            SET r:End)
        """, rooms=rooms, mazeId=maze_id, endId=end_id).consume()
    tx.run("""CYPHER 25
        UNWIND $doors AS row
        MATCH (a:Room {mazeId: $mazeId, id: row.a})
        MATCH (b:Room {mazeId: $mazeId, id: row.b})
        CREATE (a)-[:DOOR {direction: row.direction}]->(b)
        """, doors=doors, mazeId=maze_id).consume()


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", required=True, help="Neo4j connection URI")
    parser.add_argument("--db", default="neo4j", help="Database (default: neo4j)")
    parser.add_argument("--user", default="neo4j", help="Username (default: neo4j)")
    parser.add_argument("--password", "--pwd", help="Password; otherwise prompt")
    parser.add_argument("--width", type=int, default=20, help="Columns (default: 20)")
    parser.add_argument("--height", type=int, default=20, help="Rows (default: 20)")
    parser.add_argument("--spacing", "--distance", type=float, default=10,
                        help="Point distance between adjacent rooms (default: 10)")
    parser.add_argument("--loops", type=float, default=0.1,
                        help="Fraction of remaining walls to open, 0..1 (default: 0.1)")
    parser.add_argument("--min-distance", type=int, default=0,
                        help="Minimum shortest Start-End route, in doors (default: 0)")
    parser.add_argument("--seed", type=int, help="Seed for reproducible maze generation")
    parser.add_argument("--attempts", type=int, default=100,
                        help="Tries to meet --min-distance (default: 100)")
    args = parser.parse_args()
    if args.width < 2 or args.height < 2:
        parser.error("width and height must each be at least 2")
    if not math.isfinite(args.spacing) or args.spacing <= 0:
        parser.error("spacing must be a finite positive number")
    if not math.isfinite(args.spacing * max(args.width - 1, args.height - 1)):
        parser.error("grid coordinates would overflow; reduce spacing or dimensions")
    if not 0 <= args.loops <= 1:
        parser.error("loops must be between 0 and 1")
    if not 0 <= args.min_distance < args.width * args.height or args.attempts < 1:
        parser.error("min-distance must be 0..(rooms-1), and attempts must be positive")

    rng = random.Random(args.seed)
    for _ in range(args.attempts):
        doors, end, distance = generate(args.width, args.height, args.loops, rng)
        if distance >= args.min_distance:
            break
    else:
        parser.error("Could not meet min-distance. Try a larger grid, fewer loops, "
                     "a shorter distance, or more attempts. Nothing was written.")

    rooms = [{"id": y * args.width + x, "x": x * args.spacing, "y": y * args.spacing}
             for y in range(args.height) for x in range(args.width)]
    rows = [{"a": a[1] * args.width + a[0], "b": b[1] * args.width + b[0],
             "direction": direction} for a, b, direction in doors]
    maze_id = str(uuid4())
    from neo4j import GraphDatabase

    password = args.password if args.password is not None else getpass("Neo4j password: ")
    with GraphDatabase.driver(args.url, auth=(args.user, password)) as driver:
        with driver.session(database=args.db) as session:
            session.run("""CYPHER 25
                CREATE CONSTRAINT room_maze_id IF NOT EXISTS
                FOR (r:Room) REQUIRE (r.mazeId, r.id) IS UNIQUE
                """).consume()
            session.execute_write(save, maze_id, rooms, rows, end[1] * args.width + end[0])
    print(f"mazeId: {maze_id}")
    print(f"{len(rooms)} rooms, {len(doors)} doors, "
          f"{len(doors) - len(rooms) + 1} independent cycles")
    print(f"Start: (0, 0); End: {end}; shortest route: {distance} doors")


if __name__ == "__main__":
    main()
