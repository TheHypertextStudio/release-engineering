package studio.hypertext.widgets;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.util.Log;
import java.io.File;
import java.io.FileNotFoundException;

/**
 * Hands the launcher the home screen to build. Launcher3 reads this provider when its secure setting
 * `launcher3.layout.provider` names it and it starts with no layout of its own.
 *
 * It is Java and uses only the platform, because it runs in the test package's own process, without
 * the app's classes.
 */
public final class LauncherLayoutProvider extends ContentProvider {
  static final String TAG = "WidgetCollateral";

  @Override
  public boolean onCreate() {
    return true;
  }

  @Override
  public ParcelFileDescriptor openFile(Uri uri, String mode) throws FileNotFoundException {
    Log.i(TAG, "The launcher asked for its layout: " + uri);
    return ParcelFileDescriptor.open(
        new File("/data/local/tmp/widget-collateral/layout.xml"),
        ParcelFileDescriptor.MODE_READ_ONLY);
  }

  @Override
  public String getType(Uri uri) {
    return "text/xml";
  }

  @Override
  public Cursor query(Uri uri, String[] columns, String where, String[] values, String order) {
    return null;
  }

  @Override
  public Uri insert(Uri uri, ContentValues values) {
    return null;
  }

  @Override
  public int delete(Uri uri, String where, String[] values) {
    return 0;
  }

  @Override
  public int update(Uri uri, ContentValues values, String where, String[] args) {
    return 0;
  }
}
