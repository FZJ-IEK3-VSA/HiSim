"""Routing the cross-links of the Sankey figure: straight, L and Z shapes, then a grid search with a cost per bend.

A *port* is where a band leaves its source trunk or enters its target trunk, with the direction it travels there.
A route is an orthogonal polyline from the source port to the target port; it is drawn as a band of the link's width
with rounded corners. A route is *clear* when its band keeps ``clearance`` away from every trunk, branch and band of
other nodes (bands of its own two nodes may touch it, as two bands stacked on one side do).
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from hisim.postprocessing.energy_balance.figure.geometry import Box, Compass, Direction
from hisim.postprocessing.energy_balance.figure.layout import LayoutConstants

Point = Tuple[float, float]


@dataclass(frozen=True)
class Port:
    """A band's end on a trunk: the point on the trunk's edge and the direction the band travels there."""

    point: Point
    direction: Direction


@dataclass(frozen=True)
class Obstacle:
    """A box the router must avoid, its owner key and the nodes it belongs to."""

    key: str
    box: Box
    nodes: Tuple[str, ...]


@dataclass(frozen=True)
class Route:
    """The drawn route of one link: its corner points, band width, shape class and corner radii, in u.

    ``shape`` is "straight", "L", "Z", "routed" (grid search) or "failed" (no clear route; the points are then the
    straight line between the ports and the band is drawn as two stubs).
    """

    link_id: int
    points: Tuple[Point, ...]
    width: float
    shape: str
    radii: Tuple[float, ...]


@dataclass(frozen=True)
class RouteRequest:
    """One link to route: its id, both ports, its width and the two nodes it joins."""

    link_id: int
    start: Port
    end: Port
    width: float
    nodes: Tuple[str, str]


class Router:
    """Routes links between ports around obstacles."""

    #: Where a Z route turns, as fractions of the distance along its direction, tried in this order.
    Z_SPLITS: Tuple[float, ...] = (0.5, 0.3, 0.7, 0.15, 0.85)
    #: The grid search gives up after this many expanded states.
    MAX_EXPANSIONS: int = 400_000

    @staticmethod
    def shapes(start: Port, end: Port, lead: float) -> List[Tuple[str, List[Point]]]:
        """Return the simple shapes that join two ports, in the order they are tried: straight, L, then Z.

        Straight: the ports face each other on one line. L: they are perpendicular and the lines through them meet at
        least ``lead`` in front of both. Z: they travel the same way, offset sideways, with room for two turns.
        Example: from (0, 0) travelling east to (10, 2) travelling east gives the Z [(0, 0), (5, 0), (5, 2), (10, 2)].
        """
        (x0, y0), (x1, y1) = start.point, end.point
        d0, d1 = start.direction, end.direction
        result: List[Tuple[str, List[Point]]] = []
        horizontal = d0.is_horizontal
        along = (x1 - x0) * d0.vector[0] + (y1 - y0) * d0.vector[1]
        if d0 is d1:
            sideways = (y1 - y0) if horizontal else (x1 - x0)
            if abs(sideways) < 1e-6 and along > 0:
                result.append(("straight", [start.point, end.point]))
            elif along >= 2 * lead:
                for split in Router.Z_SPLITS:
                    turn = along * split
                    if turn < lead or along - turn < lead:
                        continue
                    if horizontal:
                        xm = x0 + d0.vector[0] * turn
                        result.append(("Z", [start.point, (xm, y0), (xm, y1), end.point]))
                    else:
                        ym = y0 + d0.vector[1] * turn
                        result.append(("Z", [start.point, (x0, ym), (x1, ym), end.point]))
        elif d0.is_horizontal != d1.is_horizontal:
            corner = (x1, y0) if horizontal else (x0, y1)
            before = (corner[0] - x0) * d0.vector[0] + (corner[1] - y0) * d0.vector[1]
            after = (x1 - corner[0]) * d1.vector[0] + (y1 - corner[1]) * d1.vector[1]
            if before >= lead and after >= lead:
                result.append(("L", [start.point, corner, end.point]))
        return result

    @staticmethod
    def segment_boxes(points: Sequence[Point], width: float) -> List[Box]:
        """Return the boxes of a route's straight segments as a band of ``width``; inner corners are covered by both.

        A segment's box reaches ``width / 2`` beyond each inner corner, so the corner square is covered; the two
        ends stop at the ports.
        """
        boxes = []
        half = width / 2
        last = len(points) - 2
        for k, ((x_a, y_a), (x_b, y_b)) in enumerate(zip(points, points[1:])):
            extend_a = half if k > 0 else 0.0
            extend_b = half if k < last else 0.0
            if abs(y_a - y_b) < 1e-9:
                sign = 1.0 if x_b >= x_a else -1.0
                boxes.append(Box.around(x_a - sign * extend_a, y_a - half, x_b + sign * extend_b, y_b + half))
            else:
                sign = 1.0 if y_b >= y_a else -1.0
                boxes.append(Box.around(x_a - half, y_a - sign * extend_a, x_b + half, y_b + sign * extend_b))
        return boxes

    @staticmethod
    def is_clear(points: Sequence[Point], request: RouteRequest, obstacles: Sequence[Obstacle], clearance: float) -> bool:
        """Return whether a route's band crosses no obstacle and keeps ``clearance`` from all it may not touch."""
        for box in Router.segment_boxes(points, request.width):
            for obstacle in obstacles:
                margin = 0.0 if Router.may_touch(obstacle, request) else clearance
                if box.inflated(margin).intersects(obstacle.box):
                    return False
        return True

    @staticmethod
    def may_touch(obstacle: Obstacle, request: RouteRequest) -> bool:
        """Return whether a route may run right beside an obstacle: a trunk or a band of one of the route's two nodes.

        A route starts and ends on its nodes' trunks, and two bands of the same nodes are stacked on one side with
        one seam; a branch (a terminal flow) keeps the clearance even on the route's own node, so its label has room.
        """
        own = bool(set(obstacle.nodes) & set(request.nodes))
        return own and not obstacle.key.startswith("branch:")

    @staticmethod
    def corner_radii(points: Sequence[Point], radius: float, min_radius: float) -> Optional[Tuple[float, ...]]:
        """Return the radius of every inner corner: ``radius``, reduced to the room the adjacent segments leave.

        A corner may use a whole end segment but only half of a segment it shares with another corner. Example: a
        Z with a 1 u middle segment allows 0.5 u at each corner. Returns None when a corner has less room than
        ``min_radius``.
        """
        radii = []
        count = len(points)
        for k in range(1, count - 1):
            before = Router.distance(points[k - 1], points[k]) / (1 if k == 1 else 2)
            after = Router.distance(points[k], points[k + 1]) / (1 if k == count - 2 else 2)
            room = min(before, after, radius)
            if room < min_radius - 1e-9:
                return None
            radii.append(room)
        return tuple(radii)

    @staticmethod
    def is_orthogonal(points: Sequence[Point]) -> bool:
        """Return whether every segment of a polyline is horizontal or vertical and no two consecutive ones reverse."""
        for (x_a, y_a), (x_b, y_b) in zip(points, points[1:]):
            if abs(x_a - x_b) > 1e-9 and abs(y_a - y_b) > 1e-9:
                return False
        return len(points) >= 2

    @staticmethod
    def distance(a: Point, b: Point) -> float:
        """Return the length of an orthogonal segment, in u."""
        return abs(a[0] - b[0]) + abs(a[1] - b[1])

    @staticmethod
    def simplify(points: Sequence[Point]) -> List[Point]:
        """Return a polyline without repeated points and without points in the middle of a straight run."""
        cleaned: List[Point] = []
        for point in points:
            if cleaned and Router.distance(cleaned[-1], point) < 1e-9:
                continue
            if len(cleaned) >= 2:
                (xa, ya), (xb, yb) = cleaned[-2], cleaned[-1]
                if (abs(xa - xb) < 1e-9 and abs(xb - point[0]) < 1e-9) or (abs(ya - yb) < 1e-9 and abs(yb - point[1]) < 1e-9):
                    cleaned[-1] = point
                    continue
            cleaned.append(point)
        return cleaned

    @staticmethod
    def route(request: RouteRequest, obstacles: Sequence[Obstacle], bounds: Box, constants: LayoutConstants) -> Route:
        """Route one link: the first clear simple shape, else a grid search, else a failed route.

        The corner radius is the style's, at least half the band's width plus a little so the inner edge of a
        corner does not fold over, reduced to the room the segments leave.
        """
        lead = max(constants.lead, request.width / 2 + constants.clearance + constants.grid)
        radius = max(constants.connector_radius, request.width / 2 + 0.1)
        candidates = Router.shapes(request.start, request.end, lead)
        for shape, points in candidates:
            radii = Router.corner_radii(points, radius, constants.min_radius)
            if radii is not None and Router.is_clear(points, request, obstacles, constants.clearance):
                return Route(request.link_id, tuple(points), request.width, shape, radii)
        found = GridSearch.search(request, obstacles, bounds, lead, constants)
        if found is not None and Router.is_orthogonal(found):
            radii = Router.corner_radii(found, radius, constants.min_radius)
            if radii is not None and Router.is_clear(found, request, obstacles, constants.clearance * 0.5):
                return Route(request.link_id, tuple(found), request.width, "routed", radii)
        return Route(request.link_id, (request.start.point, request.end.point), request.width, "failed", ())


class GridSearch:
    """A* over a square grid with orthogonal moves and a cost per bend, aligned with the route's start."""

    @staticmethod
    def search(request: RouteRequest, obstacles: Sequence[Obstacle], bounds: Box, lead: float, constants: LayoutConstants) -> Optional[List[Point]]:
        """Return the corner points of the cheapest grid route between the two ports, or None.

        The route leaves the start port along its direction for ``lead`` u, crosses the grid (cost: length plus
        ``bend_cost`` per turn) and arrives ``lead`` u in front of the end port, travelling into it. The last run is
        then shifted onto the end port's line, which keeps every segment orthogonal.
        """
        step = constants.grid
        d0, d1 = request.start.direction, request.end.direction
        start = (request.start.point[0] + d0.vector[0] * lead, request.start.point[1] + d0.vector[1] * lead)
        goal = (request.end.point[0] - d1.vector[0] * lead, request.end.point[1] - d1.vector[1] * lead)
        nx = int((bounds.x1 - bounds.x0) / step) + 2
        ny = int((bounds.y1 - bounds.y0) / step) + 2
        origin = (start[0] - step * round((start[0] - bounds.x0) / step), start[1] - step * round((start[1] - bounds.y0) / step))
        blocked = GridSearch.blocked_cells(request, obstacles, origin, (nx, ny), constants)

        def cell(point: Point) -> Tuple[int, int]:
            return int(round((point[0] - origin[0]) / step)), int(round((point[1] - origin[1]) / step))

        start_cell, goal_cell = cell(start), cell(goal)
        if not (0 <= goal_cell[0] < nx and 0 <= goal_cell[1] < ny and 0 <= start_cell[0] < nx and 0 <= start_cell[1] < ny):
            return None
        blocked[start_cell] = False
        blocked[goal_cell] = False
        path = GridSearch.astar(blocked, start_cell, goal_cell, Compass.ORDER.index(d0), Compass.ORDER.index(d1), constants.bend_cost / step)
        if path is None:
            return None
        corners = [(origin[0] + i * step, origin[1] + j * step) for i, j in Router.simplify([(float(i), float(j)) for i, j in path])]
        return GridSearch.attach_ends(request, corners)

    @staticmethod
    def blocked_cells(
        request: RouteRequest, obstacles: Sequence[Obstacle], origin: Point, size: Tuple[int, int], constants: LayoutConstants
    ) -> Dict[Tuple[int, int], bool]:
        """Return the grid cells a band of the request's width may not centre on, as a mapping cell -> True."""
        blocked: Dict[Tuple[int, int], bool] = {}
        step = constants.grid
        half = request.width / 2
        for obstacle in obstacles:
            box = obstacle.box.inflated(half + (0.0 if Router.may_touch(obstacle, request) else constants.clearance))
            i0 = max(0, int((box.x0 - origin[0]) / step) - 1)
            i1 = min(size[0] - 1, int((box.x1 - origin[0]) / step) + 1)
            j0 = max(0, int((box.y0 - origin[1]) / step) - 1)
            j1 = min(size[1] - 1, int((box.y1 - origin[1]) / step) + 1)
            for i in range(i0, i1 + 1):
                x = origin[0] + i * step
                if not box.x0 < x < box.x1:
                    continue
                for j in range(j0, j1 + 1):
                    if box.y0 < origin[1] + j * step < box.y1:
                        blocked[(i, j)] = True
        return blocked

    @staticmethod
    def astar(
        blocked: Dict[Tuple[int, int], bool], start: Tuple[int, int], goal: Tuple[int, int], first_heading: int, last_heading: int, bend_steps: float
    ) -> Optional[List[Tuple[int, int]]]:
        """Return the cheapest cell path from start to goal, or None.

        A state is a cell and a heading (an index into the counter-clockwise compass order); a move goes one cell
        on, straight (cost 1) or after a quarter turn (cost 1 plus ``bend_steps``); arriving with a heading other
        than ``last_heading`` costs one more bend. The heuristic is the Manhattan distance, so the path is optimal.
        """
        vectors = [(1, 0), (0, 1), (-1, 0), (0, -1)]
        best: Dict[Tuple[int, int, int], float] = {(start[0], start[1], first_heading): 0.0}
        came: Dict[Tuple[int, int, int], Tuple[int, int, int]] = {}
        frontier = [(abs(goal[0] - start[0]) + abs(goal[1] - start[1]), 0.0, (start[0], start[1], first_heading))]
        expansions = 0
        while frontier and expansions < Router.MAX_EXPANSIONS:
            _, cost, state = heapq.heappop(frontier)
            if cost > best.get(state, float("inf")) + 1e-12:
                continue
            expansions += 1
            if (state[0], state[1]) == goal and state[2] == last_heading:
                path = [state]
                while path[-1] in came:
                    path.append(came[path[-1]])
                return [(i, j) for i, j, _ in reversed(path)]
            for turn, extra in ((0, 0.0), (1, bend_steps), (3, bend_steps)):
                heading = (state[2] + turn) % 4
                nxt = (state[0] + vectors[heading][0], state[1] + vectors[heading][1], heading)
                if blocked.get((nxt[0], nxt[1]), False) and (nxt[0], nxt[1]) != goal:
                    continue
                if turn and (state[0], state[1]) == goal:
                    continue
                new_cost = cost + 1.0 + extra
                if new_cost < best.get(nxt, float("inf")) - 1e-12:
                    best[nxt] = new_cost
                    came[nxt] = state
                    heuristic = abs(goal[0] - nxt[0]) + abs(goal[1] - nxt[1])
                    heapq.heappush(frontier, (new_cost + heuristic, new_cost, nxt))
            if (state[0], state[1]) == goal and state[2] != last_heading:
                turned = (state[0], state[1], last_heading)
                new_cost = cost + bend_steps * (2 if (state[2] - last_heading) % 4 == 2 else 1)
                if new_cost < best.get(turned, float("inf")) - 1e-12:
                    best[turned] = new_cost
                    came[turned] = state
                    heapq.heappush(frontier, (new_cost, new_cost, turned))
        return None

    @staticmethod
    def attach_ends(request: RouteRequest, corners: List[Point]) -> List[Point]:
        """Join a grid path to the exact ports: prepend the start port, move the last run onto the end port's line.

        The grid is aligned with the start, so only the end can be off its port's line by up to half a cell; the
        last run (or the end of the last run) is moved onto the line, which keeps every segment orthogonal.
        """
        end, d1 = request.end.point, request.end.direction
        points = [request.start.point, *corners]
        if len(points) >= 3:
            (xa, ya), (xb, yb) = points[-2], points[-1]
            last_horizontal = abs(xa - xb) > 1e-9 >= abs(ya - yb)
            if last_horizontal == d1.is_horizontal:
                if last_horizontal:
                    points[-2], points[-1] = (xa, end[1]), (xb, end[1])
                else:
                    points[-2], points[-1] = (end[0], ya), (end[0], yb)
            elif d1.is_horizontal:
                points[-1] = (xb, end[1])
            else:
                points[-1] = (end[0], yb)
        points.append(end)
        return Router.simplify(points)
