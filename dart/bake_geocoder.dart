import 'dart:convert';
import 'dart:math' as math;

/// Lightweight offline geocoder API for a locally bundled SQLite database.
///
/// The host app supplies a SQLite implementation through [GeocoderStore].
/// No network access is performed by this module.
class GeocoderHit {
  const GeocoderHit({
    required this.kind,
    required this.name,
    required this.address,
    required this.latitude,
    required this.longitude,
    this.distanceMeters,
  });

  final String kind;
  final String name;
  final String address;
  final double latitude;
  final double longitude;
  final double? distanceMeters;
}

abstract interface class GeocoderStore {
  Future<List<Map<String, Object?>>> searchRows(
    String normalizedQuery, {
    double? latitude,
    double? longitude,
    double? radiusMeters,
    required int limit,
  });

  Future<Map<String, Object?>?> reverseRow(
    double latitude,
    double longitude, {
    required double radiusMeters,
    required double streetRadiusMeters,
  });
}

class BakeGeocoder {
  const BakeGeocoder(this.store);
  final GeocoderStore store;

  Future<List<GeocoderHit>> search(
    String query, {
    double? nearLatitude,
    double? nearLongitude,
    double? radiusMeters,
    int limit = 20,
  }) async {
    final normalized = normalize(query);
    if (normalized.isEmpty) return const [];
    final rows = await store.searchRows(
      normalized,
      latitude: nearLatitude,
      longitude: nearLongitude,
      radiusMeters: radiusMeters,
      limit: limit,
    );
    return rows.map(_hit).toList(growable: false);
  }

  Future<GeocoderHit?> reverse(
    double latitude,
    double longitude, {
    double radiusMeters = 40,
    double streetRadiusMeters = 150,
  }) async {
    final row = await store.reverseRow(
      latitude,
      longitude,
      radiusMeters: radiusMeters,
      streetRadiusMeters: streetRadiusMeters,
    );
    return row == null ? null : _hit(row);
  }

  GeocoderHit _hit(Map<String, Object?> row) => GeocoderHit(
        kind: row['kind'] as String? ?? '',
        name: row['name'] as String? ?? '',
        address: row['address'] as String? ?? '',
        latitude: (row['lat'] as num).toDouble(),
        longitude: (row['lon'] as num).toDouble(),
        distanceMeters: (row['distance_m'] as num?)?.toDouble(),
      );

  static String normalize(String value) {
    var text = value.toLowerCase().replaceAll('ё', 'е');
    const replacements = <String, String>{
      'ә': 'а', 'ғ': 'г', 'қ': 'к', 'ң': 'н',
      'ө': 'о', 'ұ': 'у', 'ү': 'у', 'һ': 'х', 'і': 'и',
    };
    replacements.forEach((from, to) => text = text.replaceAll(from, to));
    text = text.replaceAll(RegExp(r'\b(микрорайон|микрорайоны|мкр-н|мкр)\b'), 'мкр');
    text = text.replaceAll(RegExp(r'[^\w/ -]+'), ' ');
    return text.trim().replaceAll(RegExp(r'\s+'), ' ');
  }
}


/// SQLite adapter for Flutter apps using sqflite-compatible [rawQuery].
///
/// Pass an already-open database object (for example, sqflite Database).
/// The adapter performs no network access and does not own/close the database.
class SqliteGeocoderStore implements GeocoderStore {
  const SqliteGeocoderStore(this.database);
  final dynamic database;

  @override
  Future<List<Map<String, Object?>>> searchRows(
    String normalizedQuery, {
    double? latitude,
    double? longitude,
    double? radiusMeters,
    required int limit,
  }) async {
    final tokens = normalizedQuery
        .split(RegExp(r'\s+'))
        .where((token) => token.isNotEmpty && !{'мкр', 'ул', 'пр', 'дом'}.contains(token))
        .toList(growable: false);
    if (tokens.isEmpty) return const [];
    final match = tokens
        .map((token) => '"\${token.replaceAll('"', '""')}"*')
        .join(' AND ');
    final sql = StringBuffer(
      'SELECT p.*, 0.0 AS distance_m FROM places_fts '
      'JOIN places p ON p.id=places_fts.rowid '
      'WHERE places_fts MATCH ?',
    );
    final args = <Object?>[match];
    if (latitude != null && longitude != null && radiusMeters != null) {
      final dLat = radiusMeters / 110574.0;
      final dLon = radiusMeters /
          (111320.0 * _cos(latitude * math.pi / 180).abs().clamp(0.01, 1.0));
      sql.write(' AND p.lat BETWEEN ? AND ? AND p.lon BETWEEN ? AND ?');
      args.addAll([latitude - dLat, latitude + dLat, longitude - dLon, longitude + dLon]);
    }
    sql.write(' ORDER BY p.importance DESC LIMIT ?');
    args.add(limit.clamp(1, 200));
    final dynamic raw = await database.rawQuery(sql.toString(), args);
    final rows = List<Map<String, Object?>>.from(
      (raw as List).map((row) => Map<String, Object?>.from(row as Map)),
    );
    if (latitude == null || longitude == null) return rows;
    for (final row in rows) {
      row['distance_m'] = _distance(latitude, longitude,
          (row['lat'] as num).toDouble(), (row['lon'] as num).toDouble());
    }
    rows.sort((a, b) =>
        ((a['distance_m'] as num?) ?? 0).compareTo((b['distance_m'] as num?) ?? 0));
    return rows;
  }

  @override
  Future<Map<String, Object?>?> reverseRow(
    double latitude,
    double longitude, {
    required double radiusMeters,
    required double streetRadiusMeters,
  }) async {
    final dLat = streetRadiusMeters / 110574.0;
    final dLon = streetRadiusMeters /
        (111320.0 * _cos(latitude * math.pi / 180).abs().clamp(0.01, 1.0));
    final addrLat = radiusMeters / 110574.0;
    final addrLon = radiusMeters /
        (111320.0 * _cos(latitude * math.pi / 180).abs().clamp(0.01, 1.0));
    final addressRows = await _query(
      'SELECT * FROM places WHERE kind IN (\\'house\\',\\'poi\\') '
      'AND lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?',
      [latitude - addrLat, latitude + addrLat, longitude - addrLon, longitude + addrLon],
    );
    Map<String, Object?>? best;
    var bestDistance = radiusMeters;
    for (final row in addressRows) {
      final distance = _distance(latitude, longitude,
          (row['lat'] as num).toDouble(), (row['lon'] as num).toDouble());
      if (distance <= bestDistance) {
        bestDistance = distance;
        best = {...row, 'distance_m': distance};
      }
    }
    if (best != null) return best;

    final roads = await _query(
      'SELECT * FROM roads WHERE min_lat <= ? AND max_lat >= ? '
      'AND min_lon <= ? AND max_lon >= ?',
      [latitude + dLat, latitude - dLat, longitude + dLon, longitude - dLon],
    );
    for (final road in roads) {
      try {
        final coords = jsonDecode(road['geometry'] as String) as List;
        for (var i = 0; i + 1 < coords.length; i++) {
          final a = coords[i] as List, b = coords[i + 1] as List;
          final distance = _segmentDistance(latitude, longitude,
            (a[1] as num).toDouble(), (a[0] as num).toDouble(),
            (b[1] as num).toDouble(), (b[0] as num).toDouble());
          if (distance <= streetRadiusMeters && (best == null || distance < bestDistance)) {
            bestDistance = distance;
            final name = road['name'] as String? ?? '';
            best = {'kind':'street','name':name,'address':name,
              'lat':latitude,'lon':longitude,'distance_m':distance};
          }
        }
      } catch (_) { continue; }
    }
    if (best != null) return best;

    final districts = await _query(
      'SELECT * FROM districts WHERE min_lat <= ? AND max_lat >= ? '
      'AND min_lon <= ? AND max_lon >= ?',
      [latitude, latitude, longitude, longitude],
    );
    for (final district in districts) {
      try {
        final geometry = jsonDecode(district['geometry'] as String) as Map;
        if (_containsGeometry(geometry, longitude, latitude)) {
          final name = (district['name'] as String?) ??
              (district['name_ru'] as String?) ?? (district['name_kk'] as String?) ?? '';
          return {'kind':'district','name':name,'address':name,
            'lat':latitude,'lon':longitude,'distance_m':0.0};
        }
      } catch (_) { continue; }
    }
    final places = await _query(
      'SELECT * FROM places WHERE kind=\\'place\\' '
      'ORDER BY ((lat-?)*(lat-?)+(lon-?)*(lon-?)) LIMIT 1',
      [latitude, latitude, longitude, longitude],
    );
    if (places.isEmpty) return null;
    final row = places.first;
    return {...row, 'distance_m':_distance(latitude, longitude,
      (row['lat'] as num).toDouble(), (row['lon'] as num).toDouble())};
  }

  Future<List<Map<String, Object?>>> _query(String sql, List<Object?> args) async {
    final dynamic raw = await database.rawQuery(sql, args);
    return List<Map<String, Object?>>.from(
      (raw as List).map((row) => Map<String, Object?>.from(row as Map)),
    );
  }

  static double _cos(double value) => math.cos(value);

  static double _distance(double lat1, double lon1, double lat2, double lon2) {
    const earth = 6371008.8;
    final p1 = lat1 * math.pi / 180, p2 = lat2 * math.pi / 180;
    final dp = (lat2 - lat1) * math.pi / 180, dl = (lon2 - lon1) * math.pi / 180;
    final a = math.sin(dp/2)*math.sin(dp/2) +
        math.cos(p1)*math.cos(p2)*math.sin(dl/2)*math.sin(dl/2);
    return 2 * earth * math.asin(math.min(1, math.sqrt(a)));
  }

  static double _segmentDistance(double lat, double lon, double aLat, double aLon,
      double bLat, double bLon) {
    const earth = 6371008.8;
    final sy = math.pi / 180 * earth, sx = math.cos(lat * math.pi / 180) * sy;
    final px=lon*sx, py=lat*sy, ax=aLon*sx, ay=aLat*sy, bx=bLon*sx, by=bLat*sy;
    final dx=bx-ax, dy=by-ay, denom=dx*dx+dy*dy;
    final t=denom==0 ? 0.0 : (((px-ax)*dx+(py-ay)*dy)/denom).clamp(0.0,1.0);
    final ex=px-(ax+t*dx), ey=py-(ay+t*dy);
    return math.sqrt(ex*ex+ey*ey);
  }

  static bool _containsGeometry(Map geometry, double lon, double lat) {
    final type=geometry['type'], coordinates=geometry['coordinates'] as List;
    if (type=='Polygon') return _containsPolygon(coordinates,lon,lat);
    if (type=='MultiPolygon') {
      return coordinates.any((polygon)=>_containsPolygon(polygon as List,lon,lat));
    }
    return false;
  }

  static bool _containsPolygon(List rings,double lon,double lat) {
    if (rings.isEmpty || !_containsRing(rings.first as List,lon,lat)) return false;
    for (final hole in rings.skip(1)) {
      if (_containsRing(hole as List,lon,lat)) return false;
    }
    return true;
  }

  static bool _containsRing(List points,double lon,double lat) {
    var inside=false;
    for (var i=0,j=points.length-1;i<points.length;j=i++) {
      final a=points[i] as List,b=points[j] as List;
      final xi=(a[0] as num).toDouble(), yi=(a[1] as num).toDouble();
      final xj=(b[0] as num).toDouble(), yj=(b[1] as num).toDouble();
      final crosses=((yi>lat)!=(yj>lat)) &&
        (lon<(xj-xi)*(lat-yi)/((yj-yi)==0?1e-15:(yj-yi))+xi);
      if (crosses) inside=!inside;
    }
    return inside;
  }
}
