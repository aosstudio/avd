import com.android.tools.metalava.model.AnnotationManager
import com.android.tools.metalava.model.Codebase
import com.android.tools.metalava.model.CodebaseFragment
import com.android.tools.metalava.model.noOpAnnotationManager
import com.android.tools.metalava.model.FilterPredicate
import com.android.tools.metalava.model.text.ApiFile
import com.android.tools.metalava.model.text.SignatureFile
import com.android.tools.metalava.model.visitors.ApiPredicate
import com.android.tools.metalava.reporter.ThrowingReporter
import com.android.tools.metalava.stub.StubConstructorManager
import com.android.tools.metalava.stub.StubWriter
import com.android.tools.metalava.stub.StubWriterConfig
import com.android.tools.metalava.stub.createFilteringVisitorForStubs
import java.io.File

fun main(args: Array<String>) {
    val output = File(args.first())
    // Type-only diagnostic output. Final SDK stubs require product annotation handling.
    val annotations = object : AnnotationManager by noOpAnnotationManager {
        override fun normalizeInputName(qualifiedName: String): String? = null
    }
    val codebase = ApiFile.parseApi(
        SignatureFile.fromFiles(args.drop(1).map(::File)),
        codebaseConfig = Codebase.Config(annotationManager = annotations),
    )
    val config = ApiPredicate.Config()
    val fragment = CodebaseFragment.create(codebase) { delegate ->
        createFilteringVisitorForStubs(delegate, false, codebase.preFiltered, config)
    }
    check(!fragment.codebase.containsRevertedItem)
    val constructors = StubConstructorManager(fragment.codebase)
    val emit: FilterPredicate = if (fragment.codebase.preFiltered) {
        FilterPredicate { true }
    } else {
        ApiPredicate(config = config)
    }
    constructors.addConstructors(emit)
    fragment.accept(
        StubWriter(output, false, false, ThrowingReporter.INSTANCE, StubWriterConfig(), constructors)
    )
}
