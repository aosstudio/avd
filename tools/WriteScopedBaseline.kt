package aosstudio.history

import com.android.tools.metalava.model.CallableItem
import com.android.tools.metalava.model.ClassItem
import com.android.tools.metalava.model.FieldItem
import com.android.tools.metalava.model.FilterPredicate
import com.android.tools.metalava.model.SelectableItem
import com.android.tools.metalava.model.text.ApiFile
import com.android.tools.metalava.model.text.FileFormat
import com.android.tools.metalava.model.text.SignatureFile
import com.android.tools.metalava.model.text.SignatureWriter
import com.android.tools.metalava.model.visitors.ApiFilters
import com.android.tools.metalava.model.visitors.FilteringApiVisitor
import java.io.File

private fun dexSignature(item: SelectableItem): String? = when (item) {
    is ClassItem -> item.type().internalName()
    is CallableItem -> buildString {
        append(item.containingClass().type().internalName())
        append("->")
        append(item.internalName())
        item.parameters().joinTo(this, separator = "", prefix = "(", postfix = ")") {
            it.type().internalName()
        }
        append(if (item.isConstructor()) "V" else item.returnType().internalName())
    }
    is FieldItem ->
        item.containingClass().type().internalName() + "->" + item.name() + ":" + item.type().internalName()
    else -> null
}

fun main(args: Array<String>) {
    val (frameworkDeclarations, releasedSignatures, outputFile) = args
    val declarations = File(frameworkDeclarations).useLines { it.toSet() }
    val emit = FilterPredicate { item -> dexSignature(item) in declarations }
    val codebase = ApiFile.parseApi(SignatureFile.fromFiles(listOf(File(releasedSignatures))))
    File(outputFile).printWriter().use { output ->
        codebase.accept(
            FilteringApiVisitor(
                delegate = SignatureWriter(output, fileFormat = FileFormat.V2),
                inlineInheritedFields = false,
                apiFilters = ApiFilters(emit, FilterPredicate { true }),
                preFiltered = false,
                filterSuperClassType = false,
            )
        )
    }
}
