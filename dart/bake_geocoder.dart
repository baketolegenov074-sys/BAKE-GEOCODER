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
